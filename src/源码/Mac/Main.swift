import AppKit
import Darwin
import QuartzCore
import WebKit

private enum NativeAction: String {
    case home, tasks, setup, pause, quit, lead, work, review, bot
    case quota, refresh, expiry, rules, smart
}

private func extractInt64(_ value: Any?) -> Int64? {
    guard let num = value as? NSNumber,
          CFGetTypeID(num) != CFBooleanGetTypeID(),
          num.doubleValue.isFinite, abs(num.doubleValue) <= 9007199254740991,
          num.doubleValue == Double(num.int64Value) else {
        return nil
    }
    return num.int64Value
}

private func extractBool(_ value: Any?) -> Bool? {
    guard let num = value as? NSNumber,
          CFGetTypeID(num) == CFBooleanGetTypeID() else {
        return nil
    }
    return num.boolValue
}

private func formatJSError(_ error: Error) -> String {
    let ns = error as NSError
    if let msg = ns.userInfo["WKJavaScriptExceptionMessage"] as? String, !msg.isEmpty {
        if let line = ns.userInfo["WKJavaScriptExceptionLineNumber"] as? NSNumber {
            return "\(msg) (line \(line.intValue))"
        }
        return msg
    }
    return error.localizedDescription
}

private func makeCircularImage(from url: URL, diameter: CGFloat, fallback: String) -> NSImage {
    let size = NSSize(width: diameter, height: diameter)
    let source = NSImage(contentsOf: url)
    let result = NSImage(size: size, flipped: false) { rect in
        NSGraphicsContext.current?.imageInterpolation = .high
        let path = NSBezierPath(ovalIn: rect)
        path.addClip()
        if let img = source, img.size.width > 0, img.size.height > 0 {
            let scale = max(rect.width / img.size.width, rect.height / img.size.height)
            let w = img.size.width * scale
            let h = img.size.height * scale
            let drawRect = NSRect(
                x: rect.midX - w / 2,
                y: rect.midY - h / 2,
                width: w,
                height: h
            )
            img.draw(in: drawRect, from: .zero, operation: .sourceOver, fraction: 1.0)
        } else {
            srgb(0x624D3D).setFill()
            rect.fill()
            let attrs: [NSAttributedString.Key: Any] = [
                .font: NSFont.systemFont(ofSize: diameter * 0.42, weight: .semibold),
                .foregroundColor: srgb(0xFFF5E3),
            ]
            let text = NSAttributedString(string: fallback, attributes: attrs)
            let tSize = text.size()
            text.draw(at: NSPoint(x: rect.midX - tSize.width / 2, y: rect.midY - tSize.height / 2))
        }
        return true
    }
    result.isTemplate = false
    return result
}

private func makeStatusBarImage(from url: URL?) -> NSImage? {
    guard let url = url, let img = NSImage(contentsOf: url),
          img.size.width > 0, img.size.height > 0 else {
        return nil
    }
    let maxSide: CGFloat = 18
    let scale = min(maxSide / img.size.width, maxSide / img.size.height)
    img.size = NSSize(width: img.size.width * scale, height: img.size.height * scale)
    img.isTemplate = false
    return img
}

private final class WeakScriptMessageHandler: NSObject, WKScriptMessageHandler {
    private weak var target: WKScriptMessageHandler?

    init(_ target: WKScriptMessageHandler) {
        self.target = target
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        target?.userContentController(userContentController, didReceive: message)
    }
}

private func srgb(_ hex: UInt32, alpha: CGFloat = 1.0) -> NSColor {
    NSColor(
        srgbRed: CGFloat((hex >> 16) & 0xFF) / 255.0,
        green: CGFloat((hex >> 8) & 0xFF) / 255.0,
        blue: CGFloat(hex & 0xFF) / 255.0,
        alpha: alpha
    )
}

private enum WorkshopPalette {
    static let railTop = srgb(0x49392D)
    static let railBottom = srgb(0x302621)
    static let railBorder = srgb(0xFFFFFF, alpha: 0.16)
    static let cream = srgb(0xFFF5E3, alpha: 0.92)
    static let creamMuted = srgb(0xFFF5E3, alpha: 0.54)
    static let coinBorder = srgb(0xFFFFFF, alpha: 0.42)
    static let coinLitBorder = srgb(0xFCE0AC)
    static let gold = srgb(0xFFDA82)
    static let goldInk = srgb(0x3C281D)
    static let utilHover = srgb(0xFFFFFF, alpha: 0.12)
    static let pauseTintBg = srgb(0xF0B14B, alpha: 0.24)
    static let dotRunning = srgb(0x4FA97A)
    static let dotPaused = srgb(0xF0B14B)

    static let paper = srgb(0xFFFAF0)
    static let paperBorder = srgb(0xBCA07A)
    static let softCard = srgb(0xF2EBDC)
    static let divider = srgb(0xDFCDB5)
    static let ink = srgb(0x302A23)
    static let muted = srgb(0x706455)
    static let body = srgb(0x6A5949)
    static let brownBtn = srgb(0x392C21)
    static let brownBtnHover = srgb(0x58402E)
    static let neutralBtn = srgb(0xFFFDF8)
    static let neutralBtnHover = srgb(0xFFEFCC)
    static let neutralBorder = srgb(0xD6B992)
    static let pinBg = srgb(0xFFE1A4)
    static let pinInk = srgb(0x8A431B)
    static let warnBg = srgb(0xFFF0D8)
    static let warnHover = srgb(0xFCE2BA)
    static let warnInk = srgb(0x85431B)
    static let redExit = srgb(0xB63529)
    static let redExitHover = srgb(0x94291F)
    static let redExitBorder = srgb(0xA82E22)
    static let footBg = srgb(0xF5EDDE)
    static let footHover = srgb(0xEFE1C9)
    static let footInk = srgb(0x784021)
}

private struct WorkshopSnapshot {
    var loaded = false
    var paused = false
    var runningCount: Int?
    var pendingCount: Int?
    var totalJobs: Int?
    var updated: String?
    var quotaStatus = "未知"
    var five: CGFloat?
    var week: CGFloat?
    var roleNames: [String] = ["待配置", "待配置", "待配置"]
    var roleTags: [String] = ["未配置", "未配置", "未配置"]
    var hasWorkPriority = false
    var workOrderSummary: String?

    var badgeCount: Int { runningCount ?? 0 }

    private static let kindLabels: [String: String] = [
        "codex": "Codex",
        "agy": "Gemini",
        "claude": "Claude",
        "codebuddy": "CodeBuddy",
    ]
    private static let defaultKinds = ["codex", "agy", "claude", "codebuddy"]

    mutating func applyPythonData(_ data: [String: Any]) {
        loaded = true
        if let p = extractBool(data["paused"]) {
            paused = p
        }
        if let q = data["quota"] as? [String: Any] {
            let status = q["status"] as? String
            quotaStatus = status == "未查询" ? "未知" : (status ?? "未知")
            five = (q["five"] as? NSNumber).map { CGFloat($0.doubleValue/100) }
            week = (q["week"] as? NSNumber).map { CGFloat($0.doubleValue/100) }
        }
        if let u = data["updated"] as? String, !u.isEmpty {
            updated = u
        }
        if let jobs = data["jobs"] as? [[String: Any]] {
            var running = 0
            var pending = 0
            let pendingKinds: Set<String> = ["wait", "lost", "sent", "stop"]
            for job in jobs {
                let kind = (job["kind"] as? String) ?? ""
                if kind == "running" {
                    running += 1
                } else if pendingKinds.contains(kind) {
                    pending += 1
                }
            }
            runningCount = running
            pendingCount = pending
            totalJobs = jobs.count
        }
        if data.keys.contains("active") {
            if let active = data["active"] as? [String: Any] {
                let kinds = (active["kinds"] as? [String]) ?? Self.defaultKinds
                let r = (active["r"] as? [Any])?.compactMap { extractInt64($0).map(Int.init) } ?? []
                let order = (active["order"] as? [Any])?.compactMap { extractInt64($0).map(Int.init) } ?? []
                let review = extractInt64(active["review"]).map(Int.init) ?? -1
                let oldMode = extractInt64(active["old"]).map(Int.init) ?? 0

                func labelAt(_ idx: Int) -> String {
                    guard idx >= 0, idx < kinds.count else { return "待配置" }
                    let key = kinds[idx]
                    return Self.kindLabels[key] ?? key
                }

                let r0 = r.count > 0 ? r[0] : -1
                let r1 = r.count > 1 ? r[1] : -1
                let r2 = r.count > 2 ? r[2] : -1
                let extWork = (oldMode == 1 || oldMode == 3)

                let leadName = r0 >= 0 ? labelAt(r0) : "待配置"
                let leadTag = r0 >= 0 ? "当前主导" : "未配置"

                let workName: String
                let workTag: String
                if extWork {
                    workName = "原工具负责"
                    workTag = "沿用原工具"
                } else if r1 < 0 {
                    workName = "主导独做"
                    workTag = "暂不派帮手"
                } else if !order.isEmpty {
                    workName = "优先 \(labelAt(r1))"
                    workTag = "优先顺序"
                } else {
                    workName = "智能分配"
                    workTag = "自动匹配"
                }

                let reviewName: String
                let reviewTag: String
                if oldMode == 3 {
                    reviewName = "原工具负责"
                    reviewTag = "沿用原工具"
                } else if r2 < 0 {
                    reviewName = "暂无评审"
                    reviewTag = "可留空"
                } else if review < 0 {
                    reviewName = "独立评审"
                    reviewTag = "动态选派"
                } else {
                    reviewName = labelAt(review)
                    reviewTag = "指定评审"
                }

                roleNames = [leadName, workName, reviewName]
                roleTags = [leadTag, workTag, reviewTag]
                hasWorkPriority = !extWork && r1 >= 0 && !order.isEmpty
                workOrderSummary = (hasWorkPriority && order.count > 1)
                    ? order.map(labelAt).joined(separator: " → ")
                    : nil
            } else {
                roleNames = ["待配置", "待配置", "待配置"]
                roleTags = ["未配置", "未配置", "未配置"]
                hasWorkPriority = false
                workOrderSummary = nil
            }
        }
    }
}

private enum PeekSlot: String, CaseIterable, Equatable {
    case lead, work, review, tasks, quota, settings

    var roleIndex: Int? {
        switch self {
        case .lead: return 0
        case .work: return 1
        case .review: return 2
        case .tasks, .quota, .settings: return nil
        }
    }

    var title: String {
        switch self {
        case .lead: return "主导"
        case .work: return "执行"
        case .review: return "评审"
        case .tasks: return "任务记录"
        case .quota: return "额度"
        case .settings: return "侧栏设置"
        }
    }

    var duty: String {
        switch self {
        case .lead: return "定方向、拆单、合并和验收。"
        case .work: return "独立完成任务，交回成果。"
        case .review: return "审稿、双盲和挑刺，自动回避主导与作者家族。"
        case .tasks, .quota, .settings: return ""
        }
    }

    var actionLabel: String {
        switch self {
        case .lead: return "更换主导"
        case .work: return "更换执行"
        case .review: return "调整评审分工"
        case .tasks: return "查看任务记录"
        case .quota: return "查看额度明细"
        case .settings: return "打开河狸工坊 →"
        }
    }

    var primaryAction: NativeAction {
        switch self {
        case .lead: return .lead
        case .work: return .work
        case .review: return .review
        case .tasks: return .tasks
        case .quota: return .quota
        case .settings: return .home
        }
    }

    var imageFile: String? {
        switch self {
        case .lead: return "Lead.png"
        case .work: return "Work.png"
        case .review: return "Review.png"
        case .tasks, .quota, .settings: return nil
        }
    }

    var fallbackGlyph: String {
        switch self {
        case .lead: return "L"
        case .work: return "W"
        case .review: return "R"
        case .tasks, .quota, .settings: return ""
        }
    }
}

private enum DockEdge: String, CaseIterable, Equatable {
    case left, right, top, bottom

    var isHorizontal: Bool { self == .top || self == .bottom }

    var shortLabel: String {
        switch self {
        case .left: return "左"
        case .right: return "右"
        case .top: return "顶"
        case .bottom: return "底"
        }
    }

    var label: String {
        switch self {
        case .left: return "左侧"
        case .right: return "右侧"
        case .top: return "顶部"
        case .bottom: return "底部"
        }
    }
}

private struct ScreenGeometry: Equatable {
    let frame: NSRect
    let visibleFrame: NSRect
    let backingScaleFactor: CGFloat
    let isMain: Bool
    let isPrimary: Bool
}

private enum WindowGeometry {
    #if BEAVER_TESTING
    static var screensOverride: (() -> [ScreenGeometry])?
    #endif

    static func currentScreens() -> [ScreenGeometry] {
        #if BEAVER_TESTING
        if let override = screensOverride {
            return override()
        }
        #endif
        let mainScreen = NSScreen.main
        return NSScreen.screens.enumerated().map { idx, screen in
            ScreenGeometry(
                frame: screen.frame,
                visibleFrame: screen.visibleFrame,
                backingScaleFactor: screen.backingScaleFactor,
                isMain: mainScreen != nil && screen == mainScreen,
                isPrimary: idx == 0
            )
        }
    }

    private static func usableRect(of screen: ScreenGeometry) -> NSRect? {
        if screen.visibleFrame.width > 0 && screen.visibleFrame.height > 0 {
            return screen.visibleFrame
        }
        if screen.frame.width > 0 && screen.frame.height > 0 {
            return screen.frame
        }
        return nil
    }

    private static func validScreens(from screens: [ScreenGeometry]) -> [(screen: ScreenGeometry, visible: NSRect)] {
        screens.compactMap { screen in
            guard let visible = usableRect(of: screen) else { return nil }
            return (screen, visible)
        }
    }

    private static func distanceSquared(from point: NSPoint, to rect: NSRect) -> CGFloat {
        let dx = point.x < rect.minX ? rect.minX - point.x : (point.x > rect.maxX ? point.x - rect.maxX : 0)
        let dy = point.y < rect.minY ? rect.minY - point.y : (point.y > rect.maxY ? point.y - rect.maxY : 0)
        return dx * dx + dy * dy
    }

    private static func intersectionArea(_ a: NSRect, _ b: NSRect) -> CGFloat {
        let inter = a.intersection(b)
        guard !inter.isNull && !inter.isEmpty else { return 0 }
        return inter.width * inter.height
    }

    private static func priorityRank(of screen: ScreenGeometry) -> Int {
        if screen.isMain { return 2 }
        if screen.isPrimary { return 1 }
        return 0
    }

    static func initialVisibleFrame(in screens: [ScreenGeometry] = currentScreens()) -> NSRect? {
        let valid = validScreens(from: screens)
        return valid.first(where: { $0.screen.isMain })?.visible
            ?? valid.first(where: { $0.screen.isPrimary })?.visible
            ?? valid.first?.visible
    }

    static func targetVisibleFrame(for rect: NSRect, in screens: [ScreenGeometry] = currentScreens()) -> NSRect? {
        let valid = validScreens(from: screens)
        guard !valid.isEmpty else { return nil }
        let center = NSPoint(x: rect.midX, y: rect.midY)
        if let containing = valid.first(where: { $0.screen.frame.contains(center) }) {
            return containing.visible
        }
        var bestOverlap: (visible: NSRect, area: CGFloat, rank: Int)?
        for item in valid {
            let area = intersectionArea(rect, item.screen.frame)
            guard area > 0 else { continue }
            let rank = priorityRank(of: item.screen)
            if let cur = bestOverlap {
                if area > cur.area || (area == cur.area && rank > cur.rank) {
                    bestOverlap = (item.visible, area, rank)
                }
            } else {
                bestOverlap = (item.visible, area, rank)
            }
        }
        if let bestOverlap = bestOverlap {
            return bestOverlap.visible
        }
        var bestNearest: (visible: NSRect, distSq: CGFloat, rank: Int)?
        for item in valid {
            let distSq = distanceSquared(from: center, to: item.screen.frame)
            let rank = priorityRank(of: item.screen)
            if let cur = bestNearest {
                if distSq < cur.distSq || (distSq == cur.distSq && rank > cur.rank) {
                    bestNearest = (item.visible, distSq, rank)
                }
            } else {
                bestNearest = (item.visible, distSq, rank)
            }
        }
        return bestNearest?.visible ?? valid.first?.visible
    }

    static func reconcileMainWindowFrame(
        _ frame: NSRect,
        minSize: NSSize,
        in screens: [ScreenGeometry] = currentScreens()
    ) -> NSRect? {
        let valid = validScreens(from: screens)
        guard !valid.isEmpty, frame.width > 0, frame.height > 0 else { return nil }

        let titleBarH = min(36, max(12, frame.height))
        let titleBar = NSRect(x: frame.minX, y: frame.maxY - titleBarH, width: frame.width, height: titleBarH)
        let minBodyW = min(120, frame.width)
        let minBodyH = min(80, frame.height)
        let minTitleW = min(80, frame.width)
        let minTitleH = min(12, titleBarH)

        let reachable = valid.contains { _, vis in
            let bodyInter = frame.intersection(vis)
            guard !bodyInter.isNull && !bodyInter.isEmpty
                && bodyInter.width >= minBodyW && bodyInter.height >= minBodyH else {
                return false
            }
            let titleInter = titleBar.intersection(vis)
            return !titleInter.isNull && !titleInter.isEmpty
                && titleInter.width >= minTitleW && titleInter.height >= minTitleH
        }
        if reachable { return nil }

        guard let vis = targetVisibleFrame(for: frame, in: screens) else { return nil }
        let safeMinW = max(1, minSize.width)
        let safeMinH = max(1, minSize.height)
        let targetW = max(min(frame.width, vis.width), safeMinW)
        let targetH = max(min(frame.height, vis.height), safeMinH)
        let visInter = frame.intersection(vis)
        let completelyOutside = visInter.isNull || visInter.isEmpty
        let rawX = completelyOutside ? floor(vis.midX - targetW / 2) : frame.origin.x
        let rawY = completelyOutside ? floor(vis.midY - targetH / 2) : frame.origin.y
        let x = vis.width >= targetW ? min(max(rawX, vis.minX), vis.maxX - targetW) : vis.minX
        let y = vis.height >= targetH ? min(max(rawY, vis.minY), vis.maxY - targetH) : (vis.maxY - targetH)
        let next = NSRect(x: x, y: y, width: targetW, height: targetH)
        if abs(next.origin.x - frame.origin.x) < 0.5
            && abs(next.origin.y - frame.origin.y) < 0.5
            && abs(next.size.width - frame.size.width) < 0.5
            && abs(next.size.height - frame.size.height) < 0.5 {
            return nil
        }
        return next
    }
}

private final class HoverButton: NSButton {
    private var hoverArea: NSTrackingArea?
    private var isPointerInside = false {
        didSet {
            if oldValue != isPointerInside {
                updateHighlight()
                onHoverChanged?(isPointerInside)
            }
        }
    }
    var onHoverChanged: ((Bool) -> Void)?
    var isLit = false { didSet { updateHighlight() } }
    var normalBackgroundColor: NSColor = .clear { didSet { updateHighlight() } }
    var hoverBackgroundColor: NSColor = WorkshopPalette.utilHover { didSet { updateHighlight() } }
    var litBackgroundColor: NSColor? { didSet { updateHighlight() } }
    var normalBorderColor: NSColor? { didSet { updateHighlight() } }
    var litBorderColor: NSColor? { didSet { updateHighlight() } }
    var normalBorderWidth: CGFloat = 0 { didSet { updateHighlight() } }
    var litBorderWidth: CGFloat = 0 { didSet { updateHighlight() } }
    var normalTintColor: NSColor? { didSet { updateHighlight() } }
    var hoverTintColor: NSColor? { didSet { updateHighlight() } }
    var litTintColor: NSColor? { didSet { updateHighlight() } }
    weak var customTintImageView: NSImageView? { didSet { updateHighlight() } }
    override var isEnabled: Bool { didSet { updateHighlight() } }

    init(cornerRadius: CGFloat) {
        super.init(frame: .zero)
        isBordered = false
        wantsLayer = true
        layer?.cornerRadius = cornerRadius
        layer?.masksToBounds = true
        translatesAutoresizingMaskIntoConstraints = false
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let existing = hoverArea {
            removeTrackingArea(existing)
        }
        let area = NSTrackingArea(
            rect: .zero,
            options: [.mouseEnteredAndExited, .activeAlways, .inVisibleRect],
            owner: self,
            userInfo: nil
        )
        addTrackingArea(area)
        hoverArea = area
    }

    override func mouseEntered(with event: NSEvent) {
        isPointerInside = true
        super.mouseEntered(with: event)
    }

    override func mouseExited(with event: NSEvent) {
        isPointerInside = false
        super.mouseExited(with: event)
    }

    override func viewDidChangeEffectiveAppearance() {
        super.viewDidChangeEffectiveAppearance()
        updateHighlight()
    }

    override func hitTest(_ point: NSPoint) -> NSView? {
        !isHidden && frame.contains(point) ? self : nil
    }

    private func updateHighlight() {
        let hovered = isPointerInside && isEnabled
        let bg: NSColor
        if hovered {
            bg = hoverBackgroundColor
        } else if isLit {
            bg = litBackgroundColor ?? hoverBackgroundColor
        } else {
            bg = normalBackgroundColor
        }
        let border = isLit ? (litBorderColor ?? normalBorderColor) : normalBorderColor
        let tint: NSColor?
        if hovered {
            tint = hoverTintColor ?? normalTintColor
        } else if isLit {
            tint = litTintColor ?? hoverTintColor ?? normalTintColor
        } else {
            tint = normalTintColor
        }
        alphaValue = isEnabled ? 1.0 : 0.48
        effectiveAppearance.performAsCurrentDrawingAppearance {
            layer?.backgroundColor = bg.cgColor
            layer?.borderColor = border?.cgColor
            layer?.borderWidth = isLit ? litBorderWidth : normalBorderWidth
        }
        if let tint = tint {
            contentTintColor = tint
            customTintImageView?.contentTintColor = tint
        }
    }
}

private final class PillBackgroundView: NSView {
    private let gradient = CAGradientLayer()
    var isHorizontal = false {
        didSet { updateGradientDirection() }
    }

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        wantsLayer = true
        layer?.cornerRadius = 27
        layer?.masksToBounds = true
        layer?.borderWidth = 1
        layer?.borderColor = WorkshopPalette.railBorder.cgColor
        gradient.colors = [WorkshopPalette.railTop.cgColor, WorkshopPalette.railBottom.cgColor]
        updateGradientDirection()
        layer?.insertSublayer(gradient, at: 0)
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    override func layout() {
        super.layout()
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        gradient.frame = bounds
        CATransaction.commit()
    }

    private func updateGradientDirection() {
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        if isHorizontal {
            gradient.startPoint = CGPoint(x: 0, y: 0.5)
            gradient.endPoint = CGPoint(x: 1, y: 0.5)
        } else {
            gradient.startPoint = CGPoint(x: 0.5, y: 1)
            gradient.endPoint = CGPoint(x: 0.5, y: 0)
        }
        CATransaction.commit()
    }
}

private final class PeekContentView: NSView {
    private var area: NSTrackingArea?
    var onHoverChanged: ((Bool) -> Void)?

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        wantsLayer = true
        layer?.backgroundColor = WorkshopPalette.paper.cgColor
        layer?.cornerRadius = 18
        layer?.masksToBounds = true
        layer?.borderWidth = 1
        layer?.borderColor = WorkshopPalette.paperBorder.cgColor
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let existing = area { removeTrackingArea(existing) }
        let next = NSTrackingArea(
            rect: .zero,
            options: [.mouseEnteredAndExited, .activeAlways, .inVisibleRect],
            owner: self,
            userInfo: nil
        )
        addTrackingArea(next)
        area = next
    }

    override func mouseEntered(with event: NSEvent) {
        onHoverChanged?(true)
        super.mouseEntered(with: event)
    }

    override func mouseExited(with event: NSEvent) {
        onHoverChanged?(false)
        super.mouseExited(with: event)
    }
}

private final class FlippedDocumentView: NSView {
    override var isFlipped: Bool { true }
}

private final class PeekPanel: NSPanel {
    private let headless: Bool
    private let resourceURL: URL?
    private let cardView = PeekContentView()
    private let scrollView = NSScrollView()
    private let documentView = FlippedDocumentView()
    private var displayedSlot: PeekSlot?
    private let rootStack = NSStackView()
    private var widthConstraint: NSLayoutConstraint!
    private(set) var isShown = false
    private var isPinned = false
    private(set) weak var redExitButton: HoverButton?
    private(set) var quotaEmptyBarCount = 0

    var onHoverChanged: ((Bool) -> Void)? {
        didSet { cardView.onHoverChanged = onHoverChanged }
    }
    var onTogglePin: (() -> Void)?
    var onClose: (() -> Void)?
    var onEscape: (() -> Void)?
    var onAction: ((NativeAction) -> Void)?
    var onSelectEdge: ((DockEdge) -> Void)?
    var onToggleCompact: ((Bool) -> Void)?
    var onToggleDim: ((Bool) -> Void)?
    var onToggleReduceMotion: ((Bool) -> Void)?
    var onToggleAlwaysOnTop: ((Bool) -> Void)?
    var onToggleTempFront: (() -> Void)?

    private var currentPrimaryAction: NativeAction = .home
    private var edgeButtons: [DockEdge: HoverButton] = [:]

    init(resourceURL: URL?, headless: Bool) {
        self.resourceURL = resourceURL
        self.headless = headless
        super.init(
            contentRect: NSRect(x: 0, y: 0, width: 288, height: 180),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        appearance = NSAppearance(named: .aqua)
        level = .floating
        collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
        isOpaque = false
        backgroundColor = .clear
        hasShadow = true
        hidesOnDeactivate = false
        isMovableByWindowBackground = false
        isReleasedWhenClosed = false
        becomesKeyOnlyIfNeeded = false

        cardView.translatesAutoresizingMaskIntoConstraints = false
        contentView = cardView
        widthConstraint = cardView.widthAnchor.constraint(equalToConstant: 288)
        widthConstraint.isActive = true

        scrollView.drawsBackground = false
        scrollView.borderType = .noBorder
        scrollView.hasVerticalScroller = false
        scrollView.hasHorizontalScroller = false
        scrollView.autohidesScrollers = true
        scrollView.scrollerStyle = .overlay
        scrollView.translatesAutoresizingMaskIntoConstraints = false
        cardView.addSubview(scrollView)
        NSLayoutConstraint.activate([
            scrollView.leadingAnchor.constraint(equalTo: cardView.leadingAnchor),
            scrollView.trailingAnchor.constraint(equalTo: cardView.trailingAnchor),
            scrollView.topAnchor.constraint(equalTo: cardView.topAnchor),
            scrollView.bottomAnchor.constraint(equalTo: cardView.bottomAnchor),
        ])

        documentView.frame = NSRect(x: 0, y: 0, width: 288, height: 180)
        documentView.translatesAutoresizingMaskIntoConstraints = true
        documentView.autoresizingMask = [.width]
        scrollView.documentView = documentView

        rootStack.orientation = .vertical
        rootStack.alignment = .leading
        rootStack.spacing = 9
        rootStack.edgeInsets = NSEdgeInsets(top: 12, left: 14, bottom: 12, right: 14)
        rootStack.translatesAutoresizingMaskIntoConstraints = false
        documentView.addSubview(rootStack)
        NSLayoutConstraint.activate([
            rootStack.leadingAnchor.constraint(equalTo: documentView.leadingAnchor),
            rootStack.trailingAnchor.constraint(equalTo: documentView.trailingAnchor),
            rootStack.topAnchor.constraint(equalTo: documentView.topAnchor),
        ])
    }

    override var canBecomeKey: Bool { !headless && isPinned }
    override var canBecomeMain: Bool { false }

    override func cancelOperation(_ sender: Any?) {
        onEscape?()
    }

    override func keyDown(with event: NSEvent) {
        if event.keyCode == 53 {
            onEscape?()
            return
        }
        super.keyDown(with: event)
    }

    func hidePopover() {
        isShown = false
        isPinned = false
        redExitButton = nil
        quotaEmptyBarCount = 0
        if !headless {
            orderOut(nil)
        }
    }

    func showPopover(
        slot: PeekSlot,
        snapshot: WorkshopSnapshot,
        edge: DockEdge,
        isCompact: Bool,
        alwaysOnTop: Bool,
        isTempFront: Bool,
        dimWhenIdle: Bool,
        reduceMotion: Bool,
        pinned: Bool,
        focusIfPinned: Bool,
        anchorRect: NSRect,
        railFrame: NSRect,
        railWindowNumber: Int,
        visibleFrame: NSRect
    ) {
        isPinned = pinned
        currentPrimaryAction = slot.primaryAction
        let floating = alwaysOnTop || isTempFront
        collectionBehavior = SidePanel.collectionBehavior(forFloating: floating)
        level = SidePanel.windowLevel(forFloating: floating)

        let oldOffset = isShown && displayedSlot == slot ? scrollView.contentView.bounds.minY : 0
        displayedSlot = slot
        let cardWidth = min(max(220, visibleFrame.width - 16), slot == .settings ? 296 : 284)
        let innerWidth = cardWidth - 28
        widthConstraint.constant = cardWidth
        documentView.frame = NSRect(x: 0, y: 0, width: cardWidth, height: 1000)
        rebuildContent(
            slot: slot,
            snapshot: snapshot,
            edge: edge,
            isCompact: isCompact,
            alwaysOnTop: alwaysOnTop,
            isTempFront: isTempFront,
            dimWhenIdle: dimWhenIdle,
            reduceMotion: reduceMotion,
            pinned: pinned,
            innerWidth: innerWidth
        )

        documentView.layoutSubtreeIfNeeded()
        let gap: CGFloat = 10
        let margin: CGFloat = 8
        let fitHeight = ceil(rootStack.fittingSize.height)
        var maxHeight = max(110, visibleFrame.height - margin * 2)
        if edge.isHorizontal {
            let sideSpace = edge == .top
                ? railFrame.minY - gap - (visibleFrame.minY + margin)
                : (visibleFrame.maxY - margin) - (railFrame.maxY + gap)
            if sideSpace >= 140 {
                maxHeight = min(maxHeight, sideSpace)
            }
        }
        let cardHeight = min(max(110, fitHeight), maxHeight)
        scrollView.hasVerticalScroller = fitHeight > maxHeight
        documentView.frame = NSRect(x: 0, y: 0, width: cardWidth, height: max(fitHeight, cardHeight))

        func clamp(_ value: CGFloat, _ low: CGFloat, _ high: CGFloat) -> CGFloat {
            low > high ? floor((low + high) / 2) : min(max(value, low), high)
        }

        let originX: CGFloat
        let originY: CGFloat
        if edge.isHorizontal {
            originX = clamp(
                anchorRect.midX - cardWidth / 2,
                visibleFrame.minX + margin,
                visibleFrame.maxX - margin - cardWidth
            )
            originY = edge == .top
                ? clamp(railFrame.minY - gap - cardHeight, visibleFrame.minY + margin, visibleFrame.maxY - margin - cardHeight)
                : clamp(railFrame.maxY + gap, visibleFrame.minY + margin, visibleFrame.maxY - margin - cardHeight)
        } else {
            originX = edge == .left
                ? clamp(railFrame.maxX + gap, visibleFrame.minX + margin, visibleFrame.maxX - margin - cardWidth)
                : clamp(railFrame.minX - gap - cardWidth, visibleFrame.minX + margin, visibleFrame.maxX - margin - cardWidth)
            originY = clamp(
                anchorRect.midY - cardHeight / 2,
                visibleFrame.minY + margin,
                visibleFrame.maxY - margin - cardHeight
            )
        }

        setFrame(NSRect(x: originX, y: originY, width: cardWidth, height: cardHeight), display: !headless)
        cardView.layoutSubtreeIfNeeded()
        let offset = min(max(0, oldOffset), max(0, fitHeight - scrollView.contentSize.height))
        scrollView.contentView.scroll(to: NSPoint(x: 0, y: offset))
        scrollView.reflectScrolledClipView(scrollView.contentView)
        isShown = true
        if !headless {
            if floating {
                orderFrontRegardless()
            } else {
                orderFront(nil)
            }
            if pinned && focusIfPinned {
                makeKey()
            }
            if railWindowNumber > 0 {
                order(.above, relativeTo: railWindowNumber)
            }
            invalidateShadow()
        }
    }

    private func makeLabel(_ text: String, size: CGFloat, weight: NSFont.Weight = .regular, color: NSColor, maxWidth: CGFloat? = nil) -> NSTextField {
        let lbl = NSTextField(wrappingLabelWithString: text)
        lbl.font = NSFont.systemFont(ofSize: size, weight: weight)
        lbl.textColor = color
        lbl.isSelectable = false
        lbl.translatesAutoresizingMaskIntoConstraints = false
        if let maxWidth = maxWidth {
            lbl.preferredMaxLayoutWidth = maxWidth
            lbl.widthAnchor.constraint(lessThanOrEqualToConstant: maxWidth).isActive = true
            lbl.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        }
        return lbl
    }

    private func makePillButton(
        title: String,
        symbol: String? = nil,
        bg: NSColor,
        hoverBg: NSColor,
        fg: NSColor,
        border: NSColor? = nil,
        height: CGFloat = 32,
        radius: CGFloat = 12,
        action: Selector
    ) -> HoverButton {
        let btn = HoverButton(cornerRadius: radius)
        btn.normalBackgroundColor = bg
        btn.hoverBackgroundColor = hoverBg
        btn.normalBorderColor = border
        btn.normalBorderWidth = border == nil ? 0 : 1
        btn.normalTintColor = fg
        btn.hoverTintColor = fg
        btn.target = self
        btn.action = action
        btn.attributedTitle = NSAttributedString(
            string: title,
            attributes: [
                .font: NSFont.systemFont(ofSize: 12.5, weight: .semibold),
                .foregroundColor: fg,
            ]
        )
        if let symbol = symbol {
            let cfg = NSImage.SymbolConfiguration(pointSize: 12.5, weight: .semibold)
            let img = NSImage(systemSymbolName: symbol, accessibilityDescription: title)?.withSymbolConfiguration(cfg)
            img?.isTemplate = true
            btn.image = img
            btn.imagePosition = .imageLeading
            btn.imageHugsTitle = true
        }
        btn.heightAnchor.constraint(equalToConstant: height).isActive = true
        return btn
    }

    private func rebuildContent(
        slot: PeekSlot,
        snapshot: WorkshopSnapshot,
        edge: DockEdge,
        isCompact: Bool,
        alwaysOnTop: Bool,
        isTempFront: Bool,
        dimWhenIdle: Bool,
        reduceMotion: Bool,
        pinned: Bool,
        innerWidth: CGFloat
    ) {
        for view in rootStack.arrangedSubviews {
            rootStack.removeArrangedSubview(view)
            view.removeFromSuperview()
        }
        redExitButton = nil
        quotaEmptyBarCount = 0
        edgeButtons.removeAll()
        rootStack.edgeInsets = NSEdgeInsets(top: 12, left: 14, bottom: 12, right: 14)

        let subtitle: String
        switch slot {
        case .lead, .work, .review:
            let idx = slot.roleIndex ?? 0
            subtitle = snapshot.loaded ? snapshot.roleTags[idx] : "等待读取状态"
        case .tasks:
            if let run = snapshot.runningCount, let pend = snapshot.pendingCount {
                subtitle = "\(run) 单运行中 · \(pend) 单待处理"
            } else if let run = snapshot.runningCount {
                subtitle = "\(run) 单运行中 · 待处理待读取"
            } else if let pend = snapshot.pendingCount {
                subtitle = "运行中待读取 · \(pend) 单待处理"
            } else {
                subtitle = "等待读取任务状态"
            }
        case .quota:
            subtitle = "余量待核实 · 以成员页为准"
        case .settings:
            let layerText = alwaysOnTop ? "置顶" : (isTempFront ? "临时前置" : "贴在桌面")
            subtitle = "停靠\(edge.label) · \(layerText) · 本轮保留"
        }

        // Header row
        let head = NSStackView()
        head.orientation = .horizontal
        head.alignment = .top
        head.spacing = 6
        head.translatesAutoresizingMaskIntoConstraints = false

        let titleCol = NSStackView()
        titleCol.orientation = .vertical
        titleCol.alignment = .leading
        titleCol.spacing = 2
        titleCol.translatesAutoresizingMaskIntoConstraints = false
        titleCol.addArrangedSubview(makeLabel(slot.title, size: 15, weight: .semibold, color: WorkshopPalette.ink, maxWidth: innerWidth - 60))
        titleCol.addArrangedSubview(makeLabel(subtitle, size: 11.5, weight: .regular, color: WorkshopPalette.muted, maxWidth: innerWidth - 60))

        let pinBtn = HoverButton(cornerRadius: 8)
        let pinCfg = NSImage.SymbolConfiguration(pointSize: 12, weight: .medium)
        let pinImg = NSImage(systemSymbolName: pinned ? "pin.fill" : "pin", accessibilityDescription: "固定")?.withSymbolConfiguration(pinCfg)
        pinImg?.isTemplate = true
        pinBtn.image = pinImg
        pinBtn.imagePosition = .imageOnly
        pinBtn.normalBackgroundColor = pinned ? WorkshopPalette.pinBg : .clear
        pinBtn.hoverBackgroundColor = WorkshopPalette.pinBg
        pinBtn.normalTintColor = pinned ? WorkshopPalette.pinInk : WorkshopPalette.muted
        pinBtn.hoverTintColor = WorkshopPalette.pinInk
        pinBtn.toolTip = pinned ? "取消固定" : "固定面板"
        pinBtn.setAccessibilityLabel(pinned ? "取消固定" : "固定面板")
        pinBtn.target = self
        pinBtn.action = #selector(handlePinClick)

        let closeBtn = HoverButton(cornerRadius: 8)
        let closeImg = NSImage(systemSymbolName: "xmark", accessibilityDescription: "关闭")?.withSymbolConfiguration(pinCfg)
        closeImg?.isTemplate = true
        closeBtn.image = closeImg
        closeBtn.imagePosition = .imageOnly
        closeBtn.normalBackgroundColor = .clear
        closeBtn.hoverBackgroundColor = WorkshopPalette.softCard
        closeBtn.normalTintColor = WorkshopPalette.muted
        closeBtn.hoverTintColor = WorkshopPalette.ink
        closeBtn.toolTip = "关闭 (Esc)"
        closeBtn.setAccessibilityLabel("关闭")
        closeBtn.target = self
        closeBtn.action = #selector(handleCloseClick)

        NSLayoutConstraint.activate([
            pinBtn.widthAnchor.constraint(equalToConstant: 24),
            pinBtn.heightAnchor.constraint(equalToConstant: 24),
            closeBtn.widthAnchor.constraint(equalToConstant: 24),
            closeBtn.heightAnchor.constraint(equalToConstant: 24),
            head.widthAnchor.constraint(equalToConstant: innerWidth),
        ])
        // The action column is independent of the title and the pin glyph.
        titleCol.widthAnchor.constraint(equalToConstant: innerWidth - 2 * 24 - 2 * head.spacing).isActive = true
        titleCol.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        head.detachesHiddenViews = false
        titleCol.setContentHuggingPriority(.defaultLow, for: .horizontal)
        head.addArrangedSubview(titleCol)
        head.addArrangedSubview(pinBtn)
        head.addArrangedSubview(closeBtn)
        rootStack.addArrangedSubview(head)

        if let idx = slot.roleIndex {
            let box = NSView()
            box.wantsLayer = true
            box.layer?.backgroundColor = WorkshopPalette.softCard.cgColor
            box.layer?.cornerRadius = 12
            box.translatesAutoresizingMaskIntoConstraints = false

            let row = NSStackView()
            row.orientation = .horizontal
            row.alignment = .centerY
            row.spacing = 10
            row.edgeInsets = NSEdgeInsets(top: 10, left: 10, bottom: 10, right: 10)
            row.translatesAutoresizingMaskIntoConstraints = false

            let avatar = NSImageView()
            avatar.translatesAutoresizingMaskIntoConstraints = false
            let url = resourceURL?.appendingPathComponent(slot.imageFile ?? "") ?? URL(fileURLWithPath: "/nonexistent")
            avatar.image = makeCircularImage(from: url, diameter: 36, fallback: slot.fallbackGlyph)
            NSLayoutConstraint.activate([
                avatar.widthAnchor.constraint(equalToConstant: 36),
                avatar.heightAnchor.constraint(equalToConstant: 36),
            ])

            let info = NSStackView()
            info.orientation = .vertical
            info.alignment = .leading
            info.spacing = 2
            let whoText = snapshot.loaded ? snapshot.roleNames[idx] : "待读取"
            let stateText: String
            if !snapshot.loaded {
                stateText = "请打开主窗查看"
            } else if snapshot.paused {
                stateText = "新单已暂停"
            } else if slot == .work, let orderText = snapshot.workOrderSummary {
                stateText = "顺序：\(orderText)"
            } else {
                stateText = "以主窗为准"
            }
            info.addArrangedSubview(makeLabel(whoText, size: 14, weight: .semibold, color: WorkshopPalette.ink, maxWidth: innerWidth - 76))
            info.addArrangedSubview(makeLabel(stateText, size: 11.5, color: WorkshopPalette.muted, maxWidth: innerWidth - 76))

            row.addArrangedSubview(avatar)
            row.addArrangedSubview(info)
            box.addSubview(row)
            NSLayoutConstraint.activate([
                box.widthAnchor.constraint(equalToConstant: innerWidth),
                row.leadingAnchor.constraint(equalTo: box.leadingAnchor),
                row.trailingAnchor.constraint(equalTo: box.trailingAnchor),
                row.topAnchor.constraint(equalTo: box.topAnchor),
                row.bottomAnchor.constraint(equalTo: box.bottomAnchor),
            ])
            rootStack.addArrangedSubview(box)
            rootStack.addArrangedSubview(makeLabel(slot.duty, size: 12, color: WorkshopPalette.body, maxWidth: innerWidth))

            let primary = makePillButton(
                title: slot.actionLabel,
                bg: WorkshopPalette.brownBtn,
                hoverBg: WorkshopPalette.brownBtnHover,
                fg: .white,
                action: #selector(handlePrimaryClick)
            )
            primary.widthAnchor.constraint(equalToConstant: innerWidth).isActive = true
            rootStack.addArrangedSubview(primary)

            if slot == .work && snapshot.loaded && snapshot.hasWorkPriority {
                let smartBtn = makePillButton(
                    title: "恢复智能分配",
                    symbol: "arrow.counterclockwise",
                    bg: WorkshopPalette.neutralBtn,
                    hoverBg: WorkshopPalette.neutralBtnHover,
                    fg: WorkshopPalette.ink,
                    border: WorkshopPalette.neutralBorder,
                    height: 30,
                    radius: 11,
                    action: #selector(handleSmartClick)
                )
                smartBtn.toolTip = "仅进入编辑，不会立即采用"
                smartBtn.widthAnchor.constraint(equalToConstant: innerWidth).isActive = true
                rootStack.addArrangedSubview(smartBtn)
                rootStack.addArrangedSubview(makeLabel("只进编辑，不直接采用。", size: 10.5, color: WorkshopPalette.muted, maxWidth: innerWidth))
            } else if slot == .review {
                let rulesBtn = makePillButton(
                    title: "查看规则",
                    symbol: "doc.text",
                    bg: WorkshopPalette.neutralBtn,
                    hoverBg: WorkshopPalette.neutralBtnHover,
                    fg: WorkshopPalette.ink,
                    border: WorkshopPalette.neutralBorder,
                    height: 30,
                    radius: 11,
                    action: #selector(handleRulesClick)
                )
                rulesBtn.widthAnchor.constraint(equalToConstant: innerWidth).isActive = true
                rootStack.addArrangedSubview(rulesBtn)
            }
            return
        }

        if slot == .tasks {
            func makeMetricCard(label: String, value: String, highlight: Bool) -> NSView {
                let card = NSView()
                card.wantsLayer = true
                card.layer?.backgroundColor = WorkshopPalette.softCard.cgColor
                card.layer?.cornerRadius = 11
                card.translatesAutoresizingMaskIntoConstraints = false

                let col = NSStackView()
                col.orientation = .vertical
                col.alignment = .leading
                col.spacing = 2
                col.edgeInsets = NSEdgeInsets(top: 8, left: 11, bottom: 8, right: 11)
                col.translatesAutoresizingMaskIntoConstraints = false

                col.addArrangedSubview(makeLabel(label, size: 11, color: WorkshopPalette.muted))
                let valLbl = NSTextField(labelWithString: value)
                valLbl.font = NSFont.monospacedDigitSystemFont(ofSize: 18, weight: .bold)
                valLbl.textColor = highlight ? WorkshopPalette.pinInk : WorkshopPalette.ink
                col.addArrangedSubview(valLbl)

                card.addSubview(col)
                NSLayoutConstraint.activate([
                    col.leadingAnchor.constraint(equalTo: card.leadingAnchor),
                    col.trailingAnchor.constraint(equalTo: card.trailingAnchor),
                    col.topAnchor.constraint(equalTo: card.topAnchor),
                    col.bottomAnchor.constraint(equalTo: card.bottomAnchor),
                ])
                return card
            }

            let metricsRow = NSStackView()
            metricsRow.orientation = .horizontal
            metricsRow.distribution = .fillEqually
            metricsRow.spacing = 8
            metricsRow.translatesAutoresizingMaskIntoConstraints = false
            metricsRow.widthAnchor.constraint(equalToConstant: innerWidth).isActive = true

            let runVal = snapshot.runningCount.map(String.init) ?? "—"
            let pendVal = snapshot.pendingCount.map(String.init) ?? "—"
            metricsRow.addArrangedSubview(makeMetricCard(label: "运行中", value: runVal, highlight: (snapshot.runningCount ?? 0) > 0))
            metricsRow.addArrangedSubview(makeMetricCard(label: "待处理", value: pendVal, highlight: (snapshot.pendingCount ?? 0) > 0))
            rootStack.addArrangedSubview(metricsRow)

            let statusWord = !snapshot.loaded ? "状态读取中" : (snapshot.paused ? "新单已暂停" : "新单运行中")
            var parts = [statusWord]
            if let total = snapshot.totalJobs {
                parts.append(total == 0 ? "暂无工单" : "共 \(total) 单")
            }
            if let updated = snapshot.updated {
                parts.append("读取于 \(updated)")
            }
            rootStack.addArrangedSubview(makeLabel(parts.joined(separator: " · "), size: 11.5, color: WorkshopPalette.muted, maxWidth: innerWidth))

            let primary = makePillButton(
                title: slot.actionLabel,
                bg: WorkshopPalette.brownBtn,
                hoverBg: WorkshopPalette.brownBtnHover,
                fg: .white,
                action: #selector(handlePrimaryClick)
            )
            primary.widthAnchor.constraint(equalToConstant: innerWidth).isActive = true
            rootStack.addArrangedSubview(primary)
            return
        }

        if slot == .quota {
            let cardInnerWidth = innerWidth - 24

            func makeQuotaRow(label: String, ratio: CGFloat?) -> NSView {
                let row = NSStackView()
                row.orientation = .vertical
                row.alignment = .leading
                row.spacing = 4
                row.translatesAutoresizingMaskIntoConstraints = false

                let top = NSStackView()
                top.orientation = .horizontal
                top.alignment = .centerY
                top.spacing = 6
                top.translatesAutoresizingMaskIntoConstraints = false
                top.widthAnchor.constraint(equalToConstant: cardInnerWidth).isActive = true

                let nameLbl = makeLabel(label, size: 12, weight: .medium, color: WorkshopPalette.ink)
                nameLbl.setContentHuggingPriority(.defaultLow, for: .horizontal)
                let valText = ratio.map { "\(Int(round(min(max($0, 0), 1) * 100)))%" } ?? "—"
                let valLbl = NSTextField(labelWithString: valText)
                valLbl.font = NSFont.monospacedDigitSystemFont(ofSize: 12, weight: .semibold)
                valLbl.textColor = WorkshopPalette.muted
                valLbl.alignment = .right
                top.addArrangedSubview(nameLbl)
                top.addArrangedSubview(valLbl)

                let track = NSView()
                track.identifier = NSUserInterfaceItemIdentifier("quota-bar-track")
                track.translatesAutoresizingMaskIntoConstraints = false
                track.wantsLayer = true
                track.layer?.backgroundColor = WorkshopPalette.divider.cgColor
                track.layer?.cornerRadius = 3
                track.layer?.masksToBounds = true
                NSLayoutConstraint.activate([
                    track.widthAnchor.constraint(equalToConstant: cardInnerWidth),
                    track.heightAnchor.constraint(equalToConstant: 6),
                ])

                if let ratio = ratio, ratio > 0 {
                    let clamped = min(max(ratio, 0), 1)
                    let fill = NSView()
                    fill.translatesAutoresizingMaskIntoConstraints = false
                    fill.wantsLayer = true
                    fill.layer?.backgroundColor = WorkshopPalette.brownBtn.cgColor
                    fill.layer?.cornerRadius = 3
                    track.addSubview(fill)
                    NSLayoutConstraint.activate([
                        fill.leadingAnchor.constraint(equalTo: track.leadingAnchor),
                        fill.topAnchor.constraint(equalTo: track.topAnchor),
                        fill.bottomAnchor.constraint(equalTo: track.bottomAnchor),
                        fill.widthAnchor.constraint(equalToConstant: cardInnerWidth * clamped),
                    ])
                } else {
                    quotaEmptyBarCount += 1
                }

                row.addArrangedSubview(top)
                row.addArrangedSubview(track)
                return row
            }

            let geminiBox = NSView()
            geminiBox.wantsLayer = true
            geminiBox.layer?.backgroundColor = WorkshopPalette.softCard.cgColor
            geminiBox.layer?.cornerRadius = 12
            geminiBox.translatesAutoresizingMaskIntoConstraints = false

            let geminiCol = NSStackView()
            geminiCol.orientation = .vertical
            geminiCol.alignment = .leading
            geminiCol.spacing = 7
            geminiCol.edgeInsets = NSEdgeInsets(top: 10, left: 12, bottom: 10, right: 12)
            geminiCol.translatesAutoresizingMaskIntoConstraints = false

            let gHead = NSStackView()
            gHead.orientation = .horizontal
            gHead.alignment = .centerY
            gHead.translatesAutoresizingMaskIntoConstraints = false
            gHead.widthAnchor.constraint(equalToConstant: cardInnerWidth).isActive = true
            let gTitle = makeLabel("Gemini", size: 13, weight: .semibold, color: WorkshopPalette.ink)
            gTitle.setContentHuggingPriority(.defaultLow, for: .horizontal)
            let gStatus = NSTextField(labelWithString: snapshot.quotaStatus)
            gStatus.font = NSFont.systemFont(ofSize: 11, weight: .medium)
            gStatus.textColor = WorkshopPalette.muted
            gHead.addArrangedSubview(gTitle)
            gHead.addArrangedSubview(gStatus)

            geminiCol.addArrangedSubview(gHead)
            geminiCol.addArrangedSubview(makeQuotaRow(label: "5 小时", ratio: snapshot.five))
            geminiCol.addArrangedSubview(makeQuotaRow(label: "本周", ratio: snapshot.week))
            geminiBox.addSubview(geminiCol)
            NSLayoutConstraint.activate([
                geminiBox.widthAnchor.constraint(equalToConstant: innerWidth),
                geminiCol.leadingAnchor.constraint(equalTo: geminiBox.leadingAnchor),
                geminiCol.trailingAnchor.constraint(equalTo: geminiBox.trailingAnchor),
                geminiCol.topAnchor.constraint(equalTo: geminiBox.topAnchor),
                geminiCol.bottomAnchor.constraint(equalTo: geminiBox.bottomAnchor),
            ])
            rootStack.addArrangedSubview(geminiBox)

            let othersBox = NSView()
            othersBox.wantsLayer = true
            othersBox.layer?.backgroundColor = WorkshopPalette.softCard.cgColor
            othersBox.layer?.cornerRadius = 12
            othersBox.translatesAutoresizingMaskIntoConstraints = false

            let othersCol = NSStackView()
            othersCol.orientation = .vertical
            othersCol.alignment = .leading
            othersCol.spacing = 4
            othersCol.edgeInsets = NSEdgeInsets(top: 9, left: 12, bottom: 9, right: 12)
            othersCol.translatesAutoresizingMaskIntoConstraints = false

            othersCol.addArrangedSubview(makeLabel("其它三家余量未核实", size: 12, weight: .semibold, color: WorkshopPalette.ink, maxWidth: cardInnerWidth))
            for name in ["Codex", "Claude", "CodeBuddy"] {
                let r = NSStackView()
                r.orientation = .horizontal
                r.alignment = .centerY
                r.translatesAutoresizingMaskIntoConstraints = false
                r.widthAnchor.constraint(equalToConstant: cardInnerWidth).isActive = true
                let leftLbl = makeLabel(name, size: 11.5, color: WorkshopPalette.body)
                leftLbl.setContentHuggingPriority(.defaultLow, for: .horizontal)
                let rightLbl = NSTextField(labelWithString: "未核实")
                rightLbl.font = NSFont.systemFont(ofSize: 11)
                rightLbl.textColor = WorkshopPalette.muted
                r.addArrangedSubview(leftLbl)
                r.addArrangedSubview(rightLbl)
                othersCol.addArrangedSubview(r)
            }
            othersBox.addSubview(othersCol)
            NSLayoutConstraint.activate([
                othersBox.widthAnchor.constraint(equalToConstant: innerWidth),
                othersCol.leadingAnchor.constraint(equalTo: othersBox.leadingAnchor),
                othersCol.trailingAnchor.constraint(equalTo: othersBox.trailingAnchor),
                othersCol.topAnchor.constraint(equalTo: othersBox.topAnchor),
                othersCol.bottomAnchor.constraint(equalTo: othersBox.bottomAnchor),
            ])
            rootStack.addArrangedSubview(othersBox)

            let detailBtn = makePillButton(
                title: slot.actionLabel,
                bg: WorkshopPalette.brownBtn,
                hoverBg: WorkshopPalette.brownBtnHover,
                fg: .white,
                action: #selector(handlePrimaryClick)
            )
            detailBtn.widthAnchor.constraint(equalToConstant: innerWidth).isActive = true
            rootStack.addArrangedSubview(detailBtn)

            let refreshBtn = makePillButton(
                title: "刷新",
                symbol: "arrow.clockwise",
                bg: WorkshopPalette.neutralBtn,
                hoverBg: WorkshopPalette.neutralBtnHover,
                fg: WorkshopPalette.ink,
                border: WorkshopPalette.neutralBorder,
                height: 30,
                radius: 11,
                action: #selector(handleRefreshClick)
            )
            refreshBtn.widthAnchor.constraint(equalToConstant: innerWidth).isActive = true
            rootStack.addArrangedSubview(refreshBtn)
            return
        }

        // Settings pane
        let edgeGroup = NSStackView()
        edgeGroup.orientation = .vertical
        edgeGroup.alignment = .leading
        edgeGroup.spacing = 5
        edgeGroup.translatesAutoresizingMaskIntoConstraints = false
        edgeGroup.addArrangedSubview(makeLabel("停靠边缘", size: 12, weight: .semibold, color: WorkshopPalette.ink, maxWidth: innerWidth))

        let edgeRow = NSStackView()
        edgeRow.orientation = .horizontal
        edgeRow.distribution = .fillEqually
        edgeRow.spacing = 6
        edgeRow.translatesAutoresizingMaskIntoConstraints = false
        edgeRow.widthAnchor.constraint(equalToConstant: innerWidth).isActive = true
        for itemEdge in DockEdge.allCases {
            let chosen = (itemEdge == edge)
            let b = makePillButton(
                title: itemEdge.shortLabel,
                bg: chosen ? WorkshopPalette.brownBtn : WorkshopPalette.neutralBtn,
                hoverBg: chosen ? WorkshopPalette.brownBtnHover : WorkshopPalette.neutralBtnHover,
                fg: chosen ? .white : WorkshopPalette.ink,
                border: chosen ? WorkshopPalette.brownBtn : WorkshopPalette.neutralBorder,
                height: 27,
                radius: 10,
                action: #selector(handleEdgeClick(_:))
            )
            b.identifier = NSUserInterfaceItemIdentifier(itemEdge.rawValue)
            b.setAccessibilityLabel("停靠\(itemEdge.label)")
            edgeButtons[itemEdge] = b
            edgeRow.addArrangedSubview(b)
        }
        edgeGroup.addArrangedSubview(edgeRow)
        rootStack.addArrangedSubview(edgeGroup)

        func addSwitchRow(title: String, detail: String?, isOn: Bool, action: Selector) {
            let r = NSStackView()
            r.orientation = .horizontal
            r.alignment = .centerY
            r.spacing = 8
            r.translatesAutoresizingMaskIntoConstraints = false
            r.widthAnchor.constraint(equalToConstant: innerWidth).isActive = true

            let textCol = NSStackView()
            textCol.orientation = .vertical
            textCol.alignment = .leading
            textCol.spacing = 1
            textCol.addArrangedSubview(makeLabel(title, size: 12.5, weight: .medium, color: WorkshopPalette.ink, maxWidth: innerWidth - 50))
            if let detail = detail {
                textCol.addArrangedSubview(makeLabel(detail, size: 10.5, color: WorkshopPalette.muted, maxWidth: innerWidth - 50))
            }
            textCol.setContentHuggingPriority(.defaultLow, for: .horizontal)

            let sw = NSSwitch()
            sw.controlSize = .small
            sw.state = isOn ? .on : .off
            sw.target = self
            sw.action = action
            sw.setAccessibilityLabel(title)

            let controlWidth = ceil(sw.intrinsicContentSize.width)
            sw.translatesAutoresizingMaskIntoConstraints = false
            r.detachesHiddenViews = false
            r.addArrangedSubview(textCol)
            r.addArrangedSubview(sw)
            NSLayoutConstraint.activate([
                sw.widthAnchor.constraint(equalToConstant: controlWidth),
                textCol.widthAnchor.constraint(equalToConstant: innerWidth - controlWidth - r.spacing),
            ])
            textCol.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
            rootStack.addArrangedSubview(r)
        }

        addSwitchRow(title: "紧凑显示", detail: "关闭时展开露出已采用岗位说明", isOn: isCompact, action: #selector(handleCompactSwitch(_:)))
        addSwitchRow(title: "空闲淡化", detail: nil, isOn: dimWhenIdle, action: #selector(handleDimSwitch(_:)))
        addSwitchRow(title: "减少动效", detail: nil, isOn: reduceMotion, action: #selector(handleReduceMotionSwitch(_:)))

        let layerGroup = NSStackView()
        layerGroup.orientation = .vertical
        layerGroup.alignment = .leading
        layerGroup.spacing = 5
        layerGroup.translatesAutoresizingMaskIntoConstraints = false
        layerGroup.addArrangedSubview(makeLabel("显示层级", size: 12, weight: .semibold, color: WorkshopPalette.ink, maxWidth: innerWidth))

        let layerRow = NSStackView()
        layerRow.orientation = .horizontal
        layerRow.distribution = .fillEqually
        layerRow.spacing = 6
        layerRow.translatesAutoresizingMaskIntoConstraints = false
        layerRow.widthAnchor.constraint(equalToConstant: innerWidth).isActive = true

        let topBtn = makePillButton(
            title: "置顶",
            bg: alwaysOnTop ? WorkshopPalette.brownBtn : WorkshopPalette.neutralBtn,
            hoverBg: alwaysOnTop ? WorkshopPalette.brownBtnHover : WorkshopPalette.neutralBtnHover,
            fg: alwaysOnTop ? .white : WorkshopPalette.ink,
            border: alwaysOnTop ? WorkshopPalette.brownBtn : WorkshopPalette.neutralBorder,
            height: 27,
            radius: 10,
            action: #selector(handleLayerTopClick)
        )
        let deskBtn = makePillButton(
            title: "贴在桌面",
            bg: !alwaysOnTop ? WorkshopPalette.brownBtn : WorkshopPalette.neutralBtn,
            hoverBg: !alwaysOnTop ? WorkshopPalette.brownBtnHover : WorkshopPalette.neutralBtnHover,
            fg: !alwaysOnTop ? .white : WorkshopPalette.ink,
            border: !alwaysOnTop ? WorkshopPalette.brownBtn : WorkshopPalette.neutralBorder,
            height: 27,
            radius: 10,
            action: #selector(handleLayerDesktopClick)
        )
        layerRow.addArrangedSubview(topBtn)
        layerRow.addArrangedSubview(deskBtn)
        layerGroup.addArrangedSubview(layerRow)

        let tempTitle = (!alwaysOnTop && isTempFront) ? "回桌面层" : "临时前置"
        let tempSymbol = (!alwaysOnTop && isTempFront) ? "arrow.down.to.line" : "arrow.up.to.line"
        let tempBtn = makePillButton(
            title: tempTitle,
            symbol: tempSymbol,
            bg: (!alwaysOnTop && isTempFront) ? WorkshopPalette.warnBg : WorkshopPalette.neutralBtn,
            hoverBg: (!alwaysOnTop && isTempFront) ? WorkshopPalette.warnHover : WorkshopPalette.neutralBtnHover,
            fg: (!alwaysOnTop && isTempFront) ? WorkshopPalette.warnInk : WorkshopPalette.ink,
            border: WorkshopPalette.neutralBorder,
            height: 28,
            radius: 10,
            action: #selector(handleTempFrontClick)
        )
        tempBtn.isEnabled = !alwaysOnTop
        tempBtn.toolTip = alwaysOnTop ? "切到贴在桌面后可临时前置" : (isTempFront ? "放回桌面层" : "临时提到普通窗口上方")
        tempBtn.widthAnchor.constraint(equalToConstant: innerWidth).isActive = true
        layerGroup.addArrangedSubview(tempBtn)
        rootStack.addArrangedSubview(layerGroup)

        let exitBtn = makePillButton(
            title: "退出工坊",
            symbol: "power",
            bg: WorkshopPalette.redExit,
            hoverBg: WorkshopPalette.redExitHover,
            fg: .white,
            border: WorkshopPalette.redExitBorder,
            height: 32,
            radius: 11,
            action: #selector(handleExitClick)
        )
        exitBtn.identifier = NSUserInterfaceItemIdentifier("peek-red-exit")
        exitBtn.setAccessibilityLabel("退出工坊")
        exitBtn.widthAnchor.constraint(equalToConstant: innerWidth).isActive = true
        redExitButton = exitBtn
        rootStack.addArrangedSubview(exitBtn)

        let footBtn = makePillButton(
            title: "打开河狸工坊 →",
            bg: WorkshopPalette.footBg,
            hoverBg: WorkshopPalette.footHover,
            fg: WorkshopPalette.footInk,
            border: WorkshopPalette.divider,
            height: 30,
            radius: 10,
            action: #selector(handlePrimaryClick)
        )
        footBtn.widthAnchor.constraint(equalToConstant: innerWidth).isActive = true
        rootStack.addArrangedSubview(footBtn)
    }

    func visibleTextSnapshot() -> [String] {
        var out: [String] = []
        func walk(_ view: NSView) {
            if view.isHidden { return }
            if let field = view as? NSTextField, !field.stringValue.isEmpty {
                out.append(field.stringValue)
            } else if let btn = view as? NSButton {
                let t = btn.attributedTitle.string.isEmpty ? btn.title : btn.attributedTitle.string
                if !t.isEmpty { out.append(t) }
            }
            for sub in view.subviews { walk(sub) }
        }
        walk(rootStack)
        return out
    }

    func button(withTitle title: String) -> HoverButton? {
        func walk(_ view: NSView) -> HoverButton? {
            if view.isHidden { return nil }
            if let btn = view as? HoverButton {
                let t = btn.attributedTitle.string.isEmpty ? btn.title : btn.attributedTitle.string
                if t == title { return btn }
            }
            for sub in view.subviews {
                if let found = walk(sub) { return found }
            }
            return nil
        }
        return walk(rootStack)
    }

    func countVisibleRedButtons() -> Int {
        var count = 0
        func walk(_ view: NSView) {
            if view.isHidden { return }
            if let btn = view as? HoverButton,
               let c = btn.normalBackgroundColor.usingColorSpace(.sRGB),
               c.redComponent > 0.65 && c.greenComponent < 0.25 && c.blueComponent < 0.22 {
                count += 1
            }
            for sub in view.subviews { walk(sub) }
        }
        walk(rootStack)
        return count
    }

    func switchControl(labeled title: String) -> NSSwitch? {
        func walk(_ view: NSView) -> NSSwitch? {
            if view.isHidden { return nil }
            if let sw = view as? NSSwitch, sw.accessibilityLabel() == title {
                return sw
            }
            for sub in view.subviews {
                if let found = walk(sub) { return found }
            }
            return nil
        }
        return walk(rootStack)
    }

    @objc private func handlePinClick() { onTogglePin?() }
    @objc private func handleCloseClick() { onClose?() }
    @objc private func handlePrimaryClick() { onAction?(currentPrimaryAction) }
    @objc private func handleRulesClick() { onAction?(.rules) }
    @objc private func handleSmartClick() { onAction?(.smart) }
    @objc private func handleRefreshClick() { onAction?(.refresh) }
    @objc private func handleExitClick() { onAction?(.quit) }

    @objc private func handleEdgeClick(_ sender: NSButton) {
        guard let raw = sender.identifier?.rawValue, let edge = DockEdge(rawValue: raw) else { return }
        onSelectEdge?(edge)
    }

    @objc private func handleCompactSwitch(_ sender: NSSwitch) {
        onToggleCompact?(sender.state == .on)
    }

    @objc private func handleDimSwitch(_ sender: NSSwitch) {
        onToggleDim?(sender.state == .on)
    }

    @objc private func handleReduceMotionSwitch(_ sender: NSSwitch) {
        onToggleReduceMotion?(sender.state == .on)
    }

    @objc private func handleLayerTopClick() {
        onToggleAlwaysOnTop?(true)
    }

    @objc private func handleLayerDesktopClick() {
        onToggleAlwaysOnTop?(false)
    }

    @objc private func handleTempFrontClick() {
        onToggleTempFront?()
    }
}

private final class SidePanel: NSPanel {
    static let compactVerticalSize = NSSize(width: 54, height: 350)
    static let compactHorizontalSize = NSSize(width: 350, height: 54)
    static let expandedVerticalSize = NSSize(width: 142, height: 350)
    static let expandedHorizontalSize = NSSize(width: 560, height: 54)
    static let desktopLevel = NSWindow.Level(rawValue: Int(CGWindowLevelForKey(.desktopIconWindow)) + 1)
    private static let floatingBehavior: NSWindow.CollectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
    private static let desktopBehavior: NSWindow.CollectionBehavior = [.canJoinAllSpaces, .stationary, .ignoresCycle]
    private static let edgeInset: CGFloat = 10
    private static let idleFadeDelay: TimeInterval = 3.0
    private static let idleAlpha: CGFloat = 0.52
    private static let peekCloseDelay: TimeInterval = 0.30

    private struct RailRow {
        let button: HoverButton
        let iconBox: NSView
        let iconView: NSImageView
        let textStack: NSStackView
        let titleLabel: NSTextField
        let detailLabel: NSTextField?
        let trailingLabel: NSTextField?
        let width: NSLayoutConstraint
        let height: NSLayoutConstraint
        let iconWidth: NSLayoutConstraint
        let iconHeight: NSLayoutConstraint
        let iconCenterX: NSLayoutConstraint
        let iconLeading: NSLayoutConstraint
        let textLeading: NSLayoutConstraint
        let textCenterY: NSLayoutConstraint
        let textTrailingToButton: NSLayoutConstraint
        let textTrailingToTrailingLabel: NSLayoutConstraint?
        let trailingCenterY: NSLayoutConstraint?
        let trailingToButton: NSLayoutConstraint?
    }

    private let headless: Bool
    private let onAction: (NativeAction) -> Void
    private let onLayerChanged: (() -> Void)?
    var onBotHoverChanged: ((Bool) -> Void)?
    var botQuickPinned: (() -> Bool)?
    var onToggleBotQuick: (() -> Void)?
    var onDismissBotQuick: (() -> Void)?
    var onGeometryChanged: (() -> Void)?
    private let pillView = PillBackgroundView()
    private let stackView = NSStackView()
    private let gripButton = HoverButton(cornerRadius: 8)
    private let gripDotsStack = NSStackView()
    private let statusDot = NSView()
    private let gripChevron = NSImageView()
    private let gripLabel = NSTextField(labelWithString: "收起")
    private let separator = NSView()
    private var brandRow: RailRow!
    private var roleRows: [PeekSlot: RailRow] = [:]
    private var botRow: RailRow!
    private var tasksRow: RailRow!
    private var quotaRow: RailRow!
    private var settingsRow: RailRow!
    private let badgeView = NSView()
    private let badgeLabel = NSTextField(labelWithString: "")
    private var slotButtons: [PeekSlot: HoverButton] = [:]
    private let peekPanel: PeekPanel

    private var gripWidth: NSLayoutConstraint!
    private var gripHeight: NSLayoutConstraint!
    private var gripCompactVertical: [NSLayoutConstraint] = []
    private var gripCompactHorizontal: [NSLayoutConstraint] = []
    private var gripExpandedVertical: [NSLayoutConstraint] = []
    private var badgeCompactConstraints: [NSLayoutConstraint] = []
    private var badgeExpandedConstraints: [NSLayoutConstraint] = []
    private var tasksTrailingToBadge: NSLayoutConstraint!
    private var sepWidth: NSLayoutConstraint!
    private var sepHeight: NSLayoutConstraint!

    private var trackingArea: NSTrackingArea?
    private var fadeTimer: Timer?
    private var peekCloseTimer: Timer?
    private var isHovered = false
    private var isPeekHovered = false
    private var isDragging = false
    private var lastDockedFrame: NSRect?
    #if BEAVER_TESTING
    var onOrderFrontForTest: ((Bool, NSWindow.Level, NSWindow.CollectionBehavior) -> Void)?
    #endif

    private(set) var isShown = false
    private(set) var currentEdge: DockEdge = .right
    private(set) var isCompact = true
    private(set) var alwaysOnTop = true
    private(set) var isTempFront = false
    private(set) var dimWhenIdle = true
    private(set) var reduceMotion = false
    private(set) var activeSlot: PeekSlot?
    private(set) var pinnedSlot: PeekSlot?
    private(set) var isBotQuickOpen = false
    private var snapshot = WorkshopSnapshot()

    var isPanelVisible: Bool { isShown }
    var isEffectivelyFloating: Bool { alwaysOnTop || isTempFront }
    var isBrownCapsule: Bool {
        guard let c = WorkshopPalette.railTop.usingColorSpace(.sRGB),
              let b = WorkshopPalette.railBottom.usingColorSpace(.sRGB) else { return false }
        return c.redComponent > c.greenComponent && c.greenComponent > c.blueComponent
            && b.redComponent > b.greenComponent && b.greenComponent > b.blueComponent
            && (pillView.layer?.cornerRadius ?? 0) >= 24
    }
    var badgeText: String { badgeView.isHidden ? "" : badgeLabel.stringValue }
    var hasVisibleRedExitButton: Bool {
        guard activeSlot == .settings, peekPanel.isShown, let btn = peekPanel.redExitButton,
              !btn.isHidden, let c = btn.normalBackgroundColor.usingColorSpace(.sRGB) else {
            return false
        }
        return c.redComponent > 0.65 && c.greenComponent < 0.25 && c.blueComponent < 0.22
    }
    var visibleRedExitButtonCount: Int { peekPanel.isShown ? peekPanel.countVisibleRedButtons() : 0 }
    var peekVisibleTexts: [String] { peekPanel.isShown ? peekPanel.visibleTextSnapshot() : [] }
    var quotaEmptyBarCount: Int { (activeSlot == .quota && peekPanel.isShown) ? peekPanel.quotaEmptyBarCount : 0 }
    var arrangedItemIds: [String] { stackView.arrangedSubviews.map { $0.identifier?.rawValue ?? "" } }
    var roleExpandedTexts: [String] {
        var out: [String] = []
        for slot in [PeekSlot.lead, .work, .review] {
            guard let row = roleRows[slot], !row.textStack.isHidden else { continue }
            out.append(row.titleLabel.stringValue)
            if let d = row.detailLabel?.stringValue, !d.isEmpty { out.append(d) }
        }
        return out
    }
    var peekWindow: NSWindow { peekPanel }
    var isShowingPaused: Bool { snapshot.paused }

    init(
        resourceURL: URL?,
        headless: Bool = false,
        onAction: @escaping (NativeAction) -> Void,
        onLayerChanged: (() -> Void)? = nil
    ) {
        self.headless = headless
        self.onAction = onAction
        self.onLayerChanged = onLayerChanged
        self.reduceMotion = headless ? false : NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        self.peekPanel = PeekPanel(resourceURL: resourceURL, headless: headless)
        super.init(
            contentRect: NSRect(origin: .zero, size: Self.compactVerticalSize),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        appearance = NSAppearance(named: .darkAqua)
        level = .floating
        collectionBehavior = Self.floatingBehavior
        isOpaque = false
        backgroundColor = .clear
        hasShadow = true
        hidesOnDeactivate = false
        isMovableByWindowBackground = false
        isReleasedWhenClosed = false

        bindPeekCallbacks()
        buildUI(resourceURL: resourceURL)
        applyLayout(for: .right, targetSize: Self.compactVerticalSize)
        updateSnapshot(snapshot, notifyChange: false)
        placeInitially()
    }

    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }

    deinit {
        fadeTimer?.invalidate()
        peekCloseTimer?.invalidate()
    }

    private func bindPeekCallbacks() {
        peekPanel.onHoverChanged = { [weak self] inside in
            guard let self = self else { return }
            self.isPeekHovered = inside
            if inside {
                self.peekCloseTimer?.invalidate()
                self.cancelFadeAndRestore()
            } else {
                self.schedulePeekClose()
                self.scheduleFadeIfIdle()
            }
        }
        peekPanel.onTogglePin = { [weak self] in
            self?.togglePinCurrent()
        }
        peekPanel.onClose = { [weak self] in
            self?.dismissPeek()
        }
        peekPanel.onEscape = { [weak self] in
            _ = self?.handleEscape()
        }
        peekPanel.onAction = { [weak self] action in
            guard let self = self else { return }
            if action != .pause && action != .refresh {
                self.dismissPeek()
            }
            self.onAction(action)
        }
        peekPanel.onSelectEdge = { [weak self] edge in
            guard let self = self else { return }
            self.dock(to: edge, animated: false)
            self.refreshPeekIfOpen(focusIfPinned: false)
        }
        peekPanel.onToggleCompact = { [weak self] compact in
            self?.setCompactMode(compact, animated: false)
        }
        peekPanel.onToggleDim = { [weak self] enabled in
            guard let self = self else { return }
            self.dimWhenIdle = enabled
            if !enabled {
                self.cancelFadeAndRestore()
            } else {
                self.scheduleFadeIfIdle()
            }
            self.refreshPeekIfOpen(focusIfPinned: false)
        }
        peekPanel.onToggleReduceMotion = { [weak self] enabled in
            self?.setReduceMotion(enabled)
        }
        peekPanel.onToggleAlwaysOnTop = { [weak self] enabled in
            self?.setAlwaysOnTop(enabled)
        }
        peekPanel.onToggleTempFront = { [weak self] in
            self?.toggleTemporaryFront()
        }
    }

    static func windowLevel(forFloating floating: Bool) -> NSWindow.Level {
        floating ? .floating : desktopLevel
    }

    static func collectionBehavior(forFloating floating: Bool) -> NSWindow.CollectionBehavior {
        floating ? floatingBehavior : desktopBehavior
    }

    private func isRectInside(_ inner: NSRect, outer: NSRect, tolerance: CGFloat = 0.5) -> Bool {
        inner.width > 0 && inner.height > 0
            && inner.minX >= outer.minX - tolerance && inner.minY >= outer.minY - tolerance
            && inner.maxX <= outer.maxX + tolerance && inner.maxY <= outer.maxY + tolerance
    }

    private func orderPanelVisible(floating: Bool) {
        #if BEAVER_TESTING
        onOrderFrontForTest?(floating, level, collectionBehavior)
        #endif
        guard !headless else { return }
        if floating {
            orderFrontRegardless()
        } else {
            orderFront(nil)
        }
    }

    private func applyWindowLayer(orderFrontIfVisible: Bool) {
        let floating = isEffectivelyFloating
        let targetLevel = Self.windowLevel(forFloating: floating)
        let targetBehavior = Self.collectionBehavior(forFloating: floating)
        collectionBehavior = targetBehavior
        level = targetLevel
        peekPanel.collectionBehavior = targetBehavior
        peekPanel.level = targetLevel
        if orderFrontIfVisible && isShown {
            orderPanelVisible(floating: floating)
            if !headless {
                if peekPanel.isShown {
                    peekPanel.order(.above, relativeTo: windowNumber)
                }
                invalidateShadow()
            }
        }
    }

    func setAlwaysOnTop(_ enabled: Bool) {
        alwaysOnTop = enabled
        isTempFront = false
        applyWindowLayer(orderFrontIfVisible: isPanelVisible)
        refreshRowTexts()
        onLayerChanged?()
        refreshPeekIfOpen(focusIfPinned: false)
    }

    func setTemporaryFront(_ enabled: Bool) {
        if alwaysOnTop {
            isTempFront = false
            if enabled {
                if !isPanelVisible {
                    showAndScheduleFade()
                } else {
                    if !isRectInside(frame, outer: effectiveVisibleFrame().visible) {
                        dock(to: currentEdge, animated: false)
                    }
                    applyWindowLayer(orderFrontIfVisible: true)
                    cancelFadeAndRestore()
                    if !headless {
                        refreshHoverAndScheduleFade(against: lastDockedFrame ?? frame)
                    }
                }
            }
            refreshRowTexts()
            onLayerChanged?()
            return
        }
        if enabled && !isPanelVisible {
            isTempFront = true
            showAndScheduleFade()
        } else {
            isTempFront = enabled
            if enabled && isPanelVisible && !isRectInside(frame, outer: effectiveVisibleFrame().visible) {
                dock(to: currentEdge, animated: false)
            }
            applyWindowLayer(orderFrontIfVisible: isPanelVisible)
            if enabled && isPanelVisible {
                cancelFadeAndRestore()
                if !headless {
                    refreshHoverAndScheduleFade(against: lastDockedFrame ?? frame)
                }
            }
        }
        refreshRowTexts()
        onLayerChanged?()
        refreshPeekIfOpen(focusIfPinned: false)
    }

    func toggleTemporaryFront() {
        if !alwaysOnTop && isTempFront && isPanelVisible {
            setTemporaryFront(false)
        } else {
            setTemporaryFront(true)
        }
    }

    func setCompactMode(_ compact: Bool, animated: Bool = false) {
        guard isCompact != compact else { return }
        isCompact = compact
        let keepPeek = peekPanel.isShown
        dock(to: currentEdge, animated: animated && !keepPeek)
        refreshRowTexts()
        onLayerChanged?()
        if keepPeek {
            refreshPeekIfOpen(focusIfPinned: false)
        }
    }

    func setReduceMotion(_ enabled: Bool) {
        reduceMotion = enabled
        onLayerChanged?()
        refreshPeekIfOpen(focusIfPinned: false)
    }

    func showAndScheduleFade() {
        alphaValue = 1.0
        isShown = true
        applyWindowLayer(orderFrontIfVisible: false)
        dock(to: currentEdge, animated: false)
        orderPanelVisible(floating: isEffectivelyFloating)
        if !headless {
            invalidateShadow()
            refreshHoverAndScheduleFade(against: lastDockedFrame ?? frame)
        }
    }

    func hidePanel() {
        let changed = isShown || isTempFront
        fadeTimer?.invalidate()
        fadeTimer = nil
        dismissPeek()
        if isBotQuickOpen {
            onDismissBotQuick?()
        }
        isShown = false
        if isTempFront {
            isTempFront = false
            applyWindowLayer(orderFrontIfVisible: false)
            refreshRowTexts()
        }
        if !headless {
            orderOut(nil)
        }
        if changed {
            onLayerChanged?()
        }
    }

    func updateSnapshot(_ next: WorkshopSnapshot, notifyChange: Bool = true) {
        let changed = (snapshot.paused != next.paused)
            || (snapshot.runningCount != next.runningCount)
            || (snapshot.pendingCount != next.pendingCount)
        snapshot = next

        let dotColor = next.paused ? WorkshopPalette.dotPaused : WorkshopPalette.dotRunning
        pillView.effectiveAppearance.performAsCurrentDrawingAppearance {
            statusDot.layer?.backgroundColor = dotColor.cgColor
        }

        let running = next.runningCount ?? 0
        let pending = next.pendingCount ?? 0
        if running > 0 {
            badgeLabel.stringValue = running > 99 ? "99+" : "\(running)"
            badgeView.isHidden = false
        } else {
            badgeView.isHidden = true
        }
        if running > 0 && pending > 0 {
            tasksRow.button.toolTip = "任务（运行中 \(running)，待处理 \(pending)）"
        } else if running > 0 {
            tasksRow.button.toolTip = "任务（运行中 \(running)）"
        } else if pending > 0 {
            tasksRow.button.toolTip = "任务（待处理 \(pending)）"
        } else {
            tasksRow.button.toolTip = "任务"
        }
        tasksRow.button.setAccessibilityLabel(tasksRow.button.toolTip ?? "任务")

        refreshRowTexts()
        updateTasksTrailingConstraints()
        refreshPeekIfOpen(focusIfPinned: false)

        if notifyChange && changed && isPanelVisible && !headless {
            cancelFadeAndRestore()
            refreshHoverAndScheduleFade(against: frame)
        }
    }

    private func refreshRowTexts() {
        let stateWord = !snapshot.loaded ? "读取中…" : (snapshot.paused ? "新单已暂停" : "运行中")
        brandRow?.detailLabel?.stringValue = stateWord

        for slot in [PeekSlot.lead, .work, .review] {
            guard let row = roleRows[slot], let idx = slot.roleIndex else { continue }
            let who = snapshot.loaded ? snapshot.roleNames[idx] : "待读取"
            let tag = snapshot.loaded ? snapshot.roleTags[idx] : "等待读取状态"
            row.titleLabel.stringValue = "\(slot.title) · \(who)"
            row.detailLabel?.stringValue = tag
            row.button.toolTip = "\(slot.title)：\(who)"
            row.button.setAccessibilityLabel("\(slot.title)：\(who)")
        }

        let running = snapshot.runningCount ?? 0
        let pending = snapshot.pendingCount ?? 0
        if pending > 0 {
            tasksRow?.trailingLabel?.stringValue = "待 \(pending)"
        } else if running > 0 {
            tasksRow?.trailingLabel?.stringValue = "运行中"
        } else {
            tasksRow?.trailingLabel?.stringValue = "空闲"
        }
        quotaRow?.trailingLabel?.stringValue = snapshot.quotaStatus == "未知" ? "未核实" : snapshot.quotaStatus
        settingsRow?.trailingLabel?.stringValue = alwaysOnTop ? "置顶" : (isTempFront ? "前置" : "桌面")
    }

    private func updateTasksTrailingConstraints() {
        guard let row = tasksRow else { return }
        let expandedVertical = !isCompact && !currentEdge.isHorizontal
        let showBadgeInline = expandedVertical && !badgeView.isHidden
        NSLayoutConstraint.deactivate(badgeCompactConstraints)
        NSLayoutConstraint.deactivate(badgeExpandedConstraints)
        tasksTrailingToBadge?.isActive = false
        row.trailingToButton?.isActive = false
        if expandedVertical {
            NSLayoutConstraint.activate(badgeExpandedConstraints)
            if showBadgeInline {
                tasksTrailingToBadge?.isActive = true
            } else {
                row.trailingToButton?.isActive = true
            }
        } else {
            NSLayoutConstraint.activate(badgeCompactConstraints)
        }
    }

    func handleScreenParametersChanged() {
        guard !isDragging else { return }
        dock(to: currentEdge, animated: false)
        if isShown && peekPanel.isShown {
            refreshPeekIfOpen(focusIfPinned: false)
        } else if !isShown && peekPanel.isShown {
            dismissPeek()
        }
        if isShown && isEffectivelyFloating && !headless && !NSApp.isHidden && !isVisible {
            applyWindowLayer(orderFrontIfVisible: true)
        }
    }

    func handleActiveSpaceChanged() {
        guard isShown, !isDragging, isEffectivelyFloating else { return }
        if !isRectInside(frame, outer: effectiveVisibleFrame().visible) {
            dock(to: currentEdge, animated: false)
        }
        refreshPeekIfOpen(focusIfPinned: false)
        if !headless && !NSApp.isHidden {
            applyWindowLayer(orderFrontIfVisible: true)
        }
    }

    func hoverSlot(_ slot: PeekSlot) {
        guard isPanelVisible, !isDragging else { return }
        if isBotQuickOpen {
            guard botQuickPinned?() != true else { return }
            onDismissBotQuick?()
        }
        peekCloseTimer?.invalidate()
        cancelFadeAndRestore()
        if let pinned = pinnedSlot, pinned != slot {
            return
        }
        if activeSlot == slot && peekPanel.isShown {
            return
        }
        openPeek(slot: slot, pinned: pinnedSlot == slot, focusIfPinned: false)
    }

    func clickSlot(_ slot: PeekSlot) {
        guard isPanelVisible else { return }
        peekCloseTimer?.invalidate()
        cancelFadeAndRestore()
        if isBotQuickOpen {
            onDismissBotQuick?()
        }
        if pinnedSlot == slot {
            dismissPeek()
            return
        }
        pinnedSlot = slot
        openPeek(slot: slot, pinned: true, focusIfPinned: true)
    }

    func togglePinCurrent() {
        guard let slot = activeSlot else { return }
        if pinnedSlot == slot {
            pinnedSlot = nil
            openPeek(slot: slot, pinned: false, focusIfPinned: false)
            schedulePeekClose()
        } else {
            pinnedSlot = slot
            peekCloseTimer?.invalidate()
            openPeek(slot: slot, pinned: true, focusIfPinned: true)
        }
    }

    func dismissPeek() {
        peekCloseTimer?.invalidate()
        peekCloseTimer = nil
        activeSlot = nil
        pinnedSlot = nil
        isPeekHovered = false
        peekPanel.hidePopover()
        updateSlotHighlights()
        scheduleFadeIfIdle()
    }

    @discardableResult
    func handleEscape() -> Bool {
        if isBotQuickOpen {
            onDismissBotQuick?()
            return true
        }
        guard activeSlot != nil || pinnedSlot != nil else { return false }
        dismissPeek()
        return true
    }

    func triggerRedExitForSelfTest() -> Bool {
        guard let btn = peekPanel.redExitButton, btn.isEnabled else { return false }
        btn.performClick(nil)
        return true
    }

    func triggerPeekButton(titled title: String) -> Bool {
        guard peekPanel.isShown, let btn = peekPanel.button(withTitle: title), btn.isEnabled else { return false }
        btn.performClick(nil)
        return true
    }

    func triggerPeekSwitch(labeled title: String) -> Bool {
        guard peekPanel.isShown, let sw = peekPanel.switchControl(labeled: title), sw.isEnabled else { return false }
        let before = sw.state
        sw.performClick(nil)
        if headless && sw.state == before {
            sw.state = (before == .on) ? .off : .on
            if let action = sw.action {
                _ = sw.sendAction(action, to: sw.target)
            }
        }
        return true
    }

    func triggerGripClickForSelfTest() {
        gripButton.performClick(nil)
    }

    func triggerBotClickForSelfTest() {
        botRow?.button.performClick(nil)
    }

    func triggerBotHoverForSelfTest(_ inside: Bool) {
        botRow?.button.onHoverChanged?(inside)
    }

    func botButtonAnchorRect() -> NSRect {
        pillView.layoutSubtreeIfNeeded()
        if let btn = botRow?.button {
            let inWin = btn.convert(btn.bounds, to: nil)
            return NSRect(x: frame.minX + inWin.minX, y: frame.minY + inWin.minY, width: inWin.width, height: inWin.height)
        }
        return frame
    }

    func showBotMode(_ enabled: Bool) {
        botRow?.detailLabel?.stringValue = enabled ? "已开启" : "未开启"
        botRow?.button.setAccessibilityLabel(enabled ? "Bot 模式，已开启" : "Bot 模式，未开启")
    }

    func setBotQuickOpen(_ open: Bool) {
        if open && (activeSlot != nil || pinnedSlot != nil) {
            dismissPeek()
        }
        guard isBotQuickOpen != open else {
            updateSlotHighlights()
            return
        }
        isBotQuickOpen = open
        updateSlotHighlights()
        if open {
            cancelFadeAndRestore()
        } else {
            scheduleFadeIfIdle()
        }
    }

    func allArrangedItemsFitBounds(tolerance: CGFloat = 0.75) -> Bool {
        pillView.layoutSubtreeIfNeeded()
        let bounds = pillView.bounds
        guard bounds.width > 0, bounds.height > 0 else { return false }
        let visibleItems = stackView.arrangedSubviews.filter { !$0.isHidden }
        guard !visibleItems.isEmpty else { return false }
        for item in visibleItems {
            let rect = item.convert(item.bounds, to: pillView)
            guard rect.width > 0, rect.height > 0,
                  rect.minX >= bounds.minX - tolerance,
                  rect.minY >= bounds.minY - tolerance,
                  rect.maxX <= bounds.maxX + tolerance,
                  rect.maxY <= bounds.maxY + tolerance else {
                return false
            }
        }
        return true
    }

    func containsScreenPoint(_ point: NSPoint) -> Bool {
        frame.contains(point) || (peekPanel.isShown && peekPanel.frame.contains(point))
    }

    private func openPeek(slot: PeekSlot, pinned: Bool, focusIfPinned: Bool) {
        activeSlot = slot
        updateSlotHighlights()
        pillView.layoutSubtreeIfNeeded()
        let visible = effectiveVisibleFrame().visible
        let anchor: NSRect
        if let btn = slotButtons[slot] {
            let inWin = btn.convert(btn.bounds, to: nil)
            anchor = NSRect(x: frame.minX + inWin.minX, y: frame.minY + inWin.minY, width: inWin.width, height: inWin.height)
        } else {
            anchor = frame
        }
        peekPanel.showPopover(
            slot: slot,
            snapshot: snapshot,
            edge: currentEdge,
            isCompact: isCompact,
            alwaysOnTop: alwaysOnTop,
            isTempFront: isTempFront,
            dimWhenIdle: dimWhenIdle,
            reduceMotion: reduceMotion,
            pinned: pinned,
            focusIfPinned: focusIfPinned,
            anchorRect: anchor,
            railFrame: frame,
            railWindowNumber: headless ? 0 : windowNumber,
            visibleFrame: visible
        )
    }

    private func refreshPeekIfOpen(focusIfPinned: Bool) {
        guard let slot = activeSlot, peekPanel.isShown else { return }
        openPeek(slot: slot, pinned: pinnedSlot == slot, focusIfPinned: focusIfPinned)
    }

    private func updateSlotHighlights() {
        for (slot, btn) in slotButtons {
            let lit = (slot == activeSlot)
            btn.isLit = lit
            if let row = roleRows[slot] {
                let border = lit ? WorkshopPalette.coinLitBorder : WorkshopPalette.coinBorder
                let width: CGFloat = isCompact ? (lit ? 2.5 : 1.0) : (lit ? 2.0 : 1.0)
                pillView.effectiveAppearance.performAsCurrentDrawingAppearance {
                    row.iconBox.layer?.borderColor = border.cgColor
                    row.iconBox.layer?.borderWidth = width
                }
            }
        }
        if let bot = botRow {
            let lit = isBotQuickOpen
            bot.button.isLit = lit
            let border = lit ? WorkshopPalette.coinLitBorder : WorkshopPalette.coinBorder
            let width: CGFloat = isCompact ? (lit ? 2.5 : 1.0) : (lit ? 2.0 : 1.0)
            pillView.effectiveAppearance.performAsCurrentDrawingAppearance {
                bot.iconBox.layer?.borderColor = border.cgColor
                bot.iconBox.layer?.borderWidth = width
            }
        }
    }

    private func schedulePeekClose() {
        peekCloseTimer?.invalidate()
        guard !headless, pinnedSlot == nil, activeSlot != nil else { return }
        peekCloseTimer = Timer.scheduledTimer(withTimeInterval: Self.peekCloseDelay, repeats: false) { [weak self] _ in
            guard let self = self, self.pinnedSlot == nil, self.activeSlot != nil else { return }
            let loc = NSEvent.mouseLocation
            if !self.isHovered && !self.isPeekHovered && !self.frame.contains(loc) && !self.peekPanel.frame.contains(loc) {
                self.dismissPeek()
            }
        }
    }

    private func makeSingleLineLabel(_ text: String, size: CGFloat, weight: NSFont.Weight, color: NSColor) -> NSTextField {
        let lbl = NSTextField(labelWithString: text)
        lbl.font = NSFont.systemFont(ofSize: size, weight: weight)
        lbl.textColor = color
        lbl.maximumNumberOfLines = 1
        lbl.lineBreakMode = .byTruncatingTail
        lbl.usesSingleLineMode = true
        lbl.cell?.truncatesLastVisibleLine = true
        lbl.translatesAutoresizingMaskIntoConstraints = false
        lbl.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        return lbl
    }

    private func makeRailRow(
        id: String,
        cornerRadius: CGFloat,
        iconSize: CGFloat,
        title: String,
        titleSize: CGFloat,
        titleWeight: NSFont.Weight,
        hasDetail: Bool,
        hasTrailing: Bool
    ) -> RailRow {
        let btn = HoverButton(cornerRadius: cornerRadius)
        btn.identifier = NSUserInterfaceItemIdentifier(id)
        btn.title = ""
        btn.image = nil

        let iconBox = NSView()
        iconBox.translatesAutoresizingMaskIntoConstraints = false
        iconBox.wantsLayer = true
        iconBox.layer?.masksToBounds = true

        let iconView = NSImageView()
        iconView.translatesAutoresizingMaskIntoConstraints = false
        iconView.imageAlignment = .alignCenter
        iconBox.addSubview(iconView)
        NSLayoutConstraint.activate([
            iconView.leadingAnchor.constraint(equalTo: iconBox.leadingAnchor),
            iconView.trailingAnchor.constraint(equalTo: iconBox.trailingAnchor),
            iconView.topAnchor.constraint(equalTo: iconBox.topAnchor),
            iconView.bottomAnchor.constraint(equalTo: iconBox.bottomAnchor),
        ])
        btn.addSubview(iconBox)

        let textStack = NSStackView()
        textStack.orientation = .vertical
        textStack.alignment = .leading
        textStack.spacing = 1
        textStack.translatesAutoresizingMaskIntoConstraints = false
        textStack.isHidden = true
        let titleLbl = makeSingleLineLabel(title, size: titleSize, weight: titleWeight, color: WorkshopPalette.cream)
        textStack.addArrangedSubview(titleLbl)
        let detailLbl: NSTextField?
        if hasDetail {
            let d = makeSingleLineLabel("", size: 10, weight: .regular, color: WorkshopPalette.creamMuted)
            textStack.addArrangedSubview(d)
            detailLbl = d
        } else {
            detailLbl = nil
        }
        btn.addSubview(textStack)

        let trailingLbl: NSTextField?
        let textTrailingToTrailingLabel: NSLayoutConstraint?
        let trailingCenterY: NSLayoutConstraint?
        let trailingToButton: NSLayoutConstraint?
        if hasTrailing {
            let t = makeSingleLineLabel("", size: 10, weight: .medium, color: WorkshopPalette.creamMuted)
            t.alignment = .right
            t.setContentHuggingPriority(.required, for: .horizontal)
            t.setContentCompressionResistancePriority(.required, for: .horizontal)
            t.isHidden = true
            btn.addSubview(t)
            trailingLbl = t
            textTrailingToTrailingLabel = textStack.trailingAnchor.constraint(lessThanOrEqualTo: t.leadingAnchor, constant: -5)
            trailingCenterY = t.centerYAnchor.constraint(equalTo: btn.centerYAnchor)
            trailingToButton = t.trailingAnchor.constraint(equalTo: btn.trailingAnchor, constant: -8)
        } else {
            trailingLbl = nil
            textTrailingToTrailingLabel = nil
            trailingCenterY = nil
            trailingToButton = nil
        }

        let width = btn.widthAnchor.constraint(equalToConstant: iconSize)
        let height = btn.heightAnchor.constraint(equalToConstant: iconSize)
        let iconWidth = iconBox.widthAnchor.constraint(equalToConstant: iconSize)
        let iconHeight = iconBox.heightAnchor.constraint(equalToConstant: iconSize)
        let iconCenterX = iconBox.centerXAnchor.constraint(equalTo: btn.centerXAnchor)
        let iconLeading = iconBox.leadingAnchor.constraint(equalTo: btn.leadingAnchor, constant: 6)
        let textLeading = textStack.leadingAnchor.constraint(equalTo: iconBox.trailingAnchor, constant: 8)
        let textCenterY = textStack.centerYAnchor.constraint(equalTo: btn.centerYAnchor)
        let textTrailingToButton = textStack.trailingAnchor.constraint(equalTo: btn.trailingAnchor, constant: -8)

        NSLayoutConstraint.activate([
            width, height,
            iconWidth, iconHeight,
            iconBox.centerYAnchor.constraint(equalTo: btn.centerYAnchor),
            iconCenterX,
        ])

        return RailRow(
            button: btn,
            iconBox: iconBox,
            iconView: iconView,
            textStack: textStack,
            titleLabel: titleLbl,
            detailLabel: detailLbl,
            trailingLabel: trailingLbl,
            width: width,
            height: height,
            iconWidth: iconWidth,
            iconHeight: iconHeight,
            iconCenterX: iconCenterX,
            iconLeading: iconLeading,
            textLeading: textLeading,
            textCenterY: textCenterY,
            textTrailingToButton: textTrailingToButton,
            textTrailingToTrailingLabel: textTrailingToTrailingLabel,
            trailingCenterY: trailingCenterY,
            trailingToButton: trailingToButton
        )
    }

    private func configureRowMode(_ row: RailRow, width: CGFloat, height: CGFloat, iconSize: CGFloat, iconLeadingOffset: CGFloat, showText: Bool, showTrailing: Bool, cornerRadius: CGFloat) {
        row.width.constant = width
        row.height.constant = height
        row.iconWidth.constant = iconSize
        row.iconHeight.constant = iconSize
        row.iconLeading.constant = iconLeadingOffset
        row.button.layer?.cornerRadius = cornerRadius

        row.textLeading.isActive = false
        row.textCenterY.isActive = false
        row.textTrailingToButton.isActive = false
        row.textTrailingToTrailingLabel?.isActive = false
        row.trailingCenterY?.isActive = false
        row.trailingToButton?.isActive = false
        row.iconCenterX.isActive = false
        row.iconLeading.isActive = false

        row.textStack.isHidden = !showText
        row.trailingLabel?.isHidden = !showTrailing
        if showText {
            row.iconLeading.isActive = true
            row.textLeading.isActive = true
            row.textCenterY.isActive = true
            if showTrailing, let tToL = row.textTrailingToTrailingLabel, let tCY = row.trailingCenterY, let tBtn = row.trailingToButton {
                tToL.isActive = true
                tCY.isActive = true
                tBtn.isActive = true
            } else {
                row.textTrailingToButton.isActive = true
            }
        } else {
            row.iconCenterX.isActive = true
        }
    }

    private func buildUI(resourceURL: URL?) {
        pillView.frame = NSRect(origin: .zero, size: Self.compactVerticalSize)
        pillView.autoresizingMask = [.width, .height]
        contentView = pillView

        let area = NSTrackingArea(
            rect: .zero,
            options: [.mouseEnteredAndExited, .mouseMoved, .activeAlways, .inVisibleRect],
            owner: self,
            userInfo: nil
        )
        pillView.addTrackingArea(area)
        trackingArea = area

        stackView.alignment = .centerX
        stackView.distribution = .gravityAreas
        stackView.spacing = 6
        stackView.edgeInsets = NSEdgeInsets(top: 15, left: 0, bottom: 15, right: 0)
        stackView.translatesAutoresizingMaskIntoConstraints = false
        pillView.addSubview(stackView)

        NSLayoutConstraint.activate([
            stackView.leadingAnchor.constraint(equalTo: pillView.leadingAnchor),
            stackView.trailingAnchor.constraint(equalTo: pillView.trailingAnchor),
            stackView.topAnchor.constraint(equalTo: pillView.topAnchor),
            stackView.bottomAnchor.constraint(equalTo: pillView.bottomAnchor),
        ])

        gripButton.identifier = NSUserInterfaceItemIdentifier("grip")
        gripButton.title = ""
        gripButton.image = nil
        gripButton.normalBackgroundColor = .clear
        gripButton.hoverBackgroundColor = WorkshopPalette.utilHover
        gripButton.normalTintColor = WorkshopPalette.creamMuted
        gripButton.hoverTintColor = WorkshopPalette.cream
        gripButton.target = self
        gripButton.action = #selector(handleGripClick)
        gripButton.onHoverChanged = { [weak self] inside in
            if inside { self?.schedulePeekClose() }
        }

        gripDotsStack.orientation = .horizontal
        gripDotsStack.alignment = .centerY
        gripDotsStack.spacing = 2
        gripDotsStack.translatesAutoresizingMaskIntoConstraints = false
        for _ in 0..<4 {
            let dot = NSView()
            dot.translatesAutoresizingMaskIntoConstraints = false
            dot.wantsLayer = true
            dot.layer?.cornerRadius = 1.5
            dot.layer?.backgroundColor = WorkshopPalette.creamMuted.cgColor
            NSLayoutConstraint.activate([
                dot.widthAnchor.constraint(equalToConstant: 3),
                dot.heightAnchor.constraint(equalToConstant: 3),
            ])
            gripDotsStack.addArrangedSubview(dot)
        }

        statusDot.translatesAutoresizingMaskIntoConstraints = false
        statusDot.wantsLayer = true
        statusDot.layer?.cornerRadius = 3

        gripChevron.translatesAutoresizingMaskIntoConstraints = false
        gripChevron.imageScaling = .scaleProportionallyDown
        gripChevron.contentTintColor = WorkshopPalette.creamMuted
        gripButton.customTintImageView = gripChevron

        gripLabel.font = NSFont.systemFont(ofSize: 10, weight: .medium)
        gripLabel.textColor = WorkshopPalette.creamMuted
        gripLabel.translatesAutoresizingMaskIntoConstraints = false
        gripLabel.isHidden = true

        gripButton.addSubview(statusDot)
        gripButton.addSubview(gripDotsStack)
        gripButton.addSubview(gripChevron)
        gripButton.addSubview(gripLabel)

        gripWidth = gripButton.widthAnchor.constraint(equalToConstant: 44)
        gripHeight = gripButton.heightAnchor.constraint(equalToConstant: 17)
        NSLayoutConstraint.activate([
            gripWidth, gripHeight,
            statusDot.widthAnchor.constraint(equalToConstant: 6),
            statusDot.heightAnchor.constraint(equalToConstant: 6),
            gripChevron.widthAnchor.constraint(equalToConstant: 9),
            gripChevron.heightAnchor.constraint(equalToConstant: 9),
        ])
        gripCompactVertical = [
            statusDot.centerXAnchor.constraint(equalTo: gripButton.centerXAnchor, constant: -15),
            statusDot.centerYAnchor.constraint(equalTo: gripButton.centerYAnchor),
            gripDotsStack.centerXAnchor.constraint(equalTo: gripButton.centerXAnchor),
            gripDotsStack.centerYAnchor.constraint(equalTo: gripButton.centerYAnchor),
            gripChevron.centerXAnchor.constraint(equalTo: gripButton.centerXAnchor, constant: 15),
            gripChevron.centerYAnchor.constraint(equalTo: gripButton.centerYAnchor),
        ]
        gripCompactHorizontal = [
            statusDot.centerXAnchor.constraint(equalTo: gripButton.centerXAnchor),
            statusDot.centerYAnchor.constraint(equalTo: gripButton.centerYAnchor, constant: 15),
            gripDotsStack.centerXAnchor.constraint(equalTo: gripButton.centerXAnchor),
            gripDotsStack.centerYAnchor.constraint(equalTo: gripButton.centerYAnchor),
            gripChevron.centerXAnchor.constraint(equalTo: gripButton.centerXAnchor),
            gripChevron.centerYAnchor.constraint(equalTo: gripButton.centerYAnchor, constant: -15),
        ]
        gripExpandedVertical = [
            statusDot.leadingAnchor.constraint(equalTo: gripButton.leadingAnchor, constant: 8),
            statusDot.centerYAnchor.constraint(equalTo: gripButton.centerYAnchor),
            gripDotsStack.leadingAnchor.constraint(equalTo: gripButton.leadingAnchor, constant: 20),
            gripDotsStack.centerYAnchor.constraint(equalTo: gripButton.centerYAnchor),
            gripLabel.trailingAnchor.constraint(equalTo: gripButton.trailingAnchor, constant: -21),
            gripLabel.centerYAnchor.constraint(equalTo: gripButton.centerYAnchor),
            gripChevron.trailingAnchor.constraint(equalTo: gripButton.trailingAnchor, constant: -8),
            gripChevron.centerYAnchor.constraint(equalTo: gripButton.centerYAnchor),
        ]
        stackView.addArrangedSubview(gripButton)

        let brand = makeRailRow(
            id: "brand",
            cornerRadius: 14,
            iconSize: 24,
            title: "河狸工坊",
            titleSize: 12.5,
            titleWeight: .semibold,
            hasDetail: true,
            hasTrailing: false
        )
        let brandURL = resourceURL?.appendingPathComponent("Brand.png") ?? URL(fileURLWithPath: "/nonexistent/Brand.png")
        brand.iconView.image = makeCircularImage(from: brandURL, diameter: 24, fallback: "狸")
        brand.iconView.imageScaling = .scaleProportionallyDown
        brand.button.toolTip = "打开河狸工坊"
        brand.button.setAccessibilityLabel("打开河狸工坊")
        brand.button.hoverBackgroundColor = WorkshopPalette.utilHover
        brand.button.target = self
        brand.button.action = #selector(handleBrandClick)
        brand.button.onHoverChanged = { [weak self] inside in
            if inside { self?.schedulePeekClose() }
        }
        brandRow = brand
        stackView.addArrangedSubview(brand.button)

        for slot in [PeekSlot.lead, .work, .review] {
            let row = makeRailRow(
                id: slot.rawValue,
                cornerRadius: 17,
                iconSize: 34,
                title: slot.title,
                titleSize: 11.5,
                titleWeight: .semibold,
                hasDetail: true,
                hasTrailing: false
            )
            let url = resourceURL?.appendingPathComponent(slot.imageFile ?? "") ?? URL(fileURLWithPath: "/nonexistent")
            row.iconView.image = makeCircularImage(from: url, diameter: 34, fallback: slot.fallbackGlyph)
            row.iconView.imageScaling = .scaleProportionallyUpOrDown
            row.iconBox.layer?.cornerRadius = 17
            row.iconBox.layer?.borderColor = WorkshopPalette.coinBorder.cgColor
            row.iconBox.layer?.borderWidth = 1
            row.button.toolTip = "\(slot.title)详情"
            row.button.setAccessibilityLabel("\(slot.title)详情")
            row.button.litBorderColor = WorkshopPalette.coinLitBorder
            row.button.target = self
            row.button.action = #selector(handleSlotClick(_:))
            row.button.onHoverChanged = { [weak self] inside in
                if inside {
                    self?.hoverSlot(slot)
                } else {
                    self?.schedulePeekClose()
                }
            }
            roleRows[slot] = row
            slotButtons[slot] = row.button
            stackView.addArrangedSubview(row.button)
        }

        let bot = makeRailRow(
            id: "bot",
            cornerRadius: 17,
            iconSize: 34,
            title: "Bot 模式",
            titleSize: 11.5,
            titleWeight: .semibold,
            hasDetail: true,
            hasTrailing: false
        )
        bot.detailLabel?.stringValue = "点击固定"
        let botURL = resourceURL?.appendingPathComponent("Bot.png") ?? URL(fileURLWithPath: "/nonexistent/Bot.png")
        bot.iconView.image = makeCircularImage(from: botURL, diameter: 34, fallback: "B")
        bot.iconView.imageScaling = .scaleProportionallyUpOrDown
        bot.iconBox.layer?.cornerRadius = 17
        bot.iconBox.layer?.borderColor = WorkshopPalette.coinBorder.cgColor
        bot.iconBox.layer?.borderWidth = 1
        bot.button.toolTip = "Bot 模式"
        bot.button.setAccessibilityLabel("Bot 模式")
        bot.button.litBorderColor = WorkshopPalette.coinLitBorder
        bot.button.target = self
        bot.button.action = #selector(handleBotClick)
        bot.button.onHoverChanged = { [weak self] inside in
            guard let self, !self.isDragging else { return }
            if !inside || (self.isPanelVisible && self.pinnedSlot == nil) {
                self.onBotHoverChanged?(inside)
            }
            if inside { self.cancelFadeAndRestore() } else { self.scheduleFadeIfIdle() }
        }
        botRow = bot
        stackView.addArrangedSubview(bot.button)

        separator.identifier = NSUserInterfaceItemIdentifier("separator")
        separator.translatesAutoresizingMaskIntoConstraints = false
        separator.wantsLayer = true
        separator.layer?.backgroundColor = WorkshopPalette.railBorder.cgColor
        sepWidth = separator.widthAnchor.constraint(equalToConstant: 22)
        sepHeight = separator.heightAnchor.constraint(equalToConstant: 1)
        NSLayoutConstraint.activate([sepWidth, sepHeight])
        stackView.addArrangedSubview(separator)

        func makeUtilRow(slot: PeekSlot, symbol: String, title: String, tip: String) -> RailRow {
            let row = makeRailRow(
                id: slot.rawValue,
                cornerRadius: 8,
                iconSize: 16,
                title: title,
                titleSize: 12,
                titleWeight: .medium,
                hasDetail: false,
                hasTrailing: true
            )
            let cfg = NSImage.SymbolConfiguration(pointSize: 13.5, weight: .medium)
            let img = NSImage(systemSymbolName: symbol, accessibilityDescription: tip)?.withSymbolConfiguration(cfg)
            img?.isTemplate = true
            row.iconView.image = img
            row.iconView.imageScaling = .scaleProportionallyDown
            row.button.customTintImageView = row.iconView
            row.button.normalTintColor = WorkshopPalette.cream
            row.button.hoverTintColor = WorkshopPalette.gold
            row.button.litTintColor = WorkshopPalette.gold
            row.button.normalBackgroundColor = .clear
            row.button.hoverBackgroundColor = WorkshopPalette.utilHover
            row.button.litBackgroundColor = WorkshopPalette.utilHover
            row.button.toolTip = tip
            row.button.setAccessibilityLabel(tip)
            row.button.target = self
            row.button.action = #selector(handleSlotClick(_:))
            row.button.onHoverChanged = { [weak self] inside in
                if inside { self?.hoverSlot(slot) } else { self?.schedulePeekClose() }
            }
            slotButtons[slot] = row.button
            return row
        }

        tasksRow = makeUtilRow(slot: .tasks, symbol: "tray.full", title: "任务", tip: "任务")
        setupBadge(on: tasksRow.button)
        quotaRow = makeUtilRow(slot: .quota, symbol: "chart.pie.fill", title: "额度", tip: "额度")
        settingsRow = makeUtilRow(slot: .settings, symbol: "gearshape.fill", title: "设置", tip: "侧栏设置")

        stackView.addArrangedSubview(tasksRow.button)
        stackView.addArrangedSubview(quotaRow.button)
        stackView.addArrangedSubview(settingsRow.button)
    }

    private func setupBadge(on button: NSButton) {
        badgeView.translatesAutoresizingMaskIntoConstraints = false
        badgeView.wantsLayer = true
        badgeView.layer?.backgroundColor = WorkshopPalette.gold.cgColor
        badgeView.layer?.cornerRadius = 6.5
        badgeView.isHidden = true

        badgeLabel.translatesAutoresizingMaskIntoConstraints = false
        badgeLabel.font = NSFont.monospacedDigitSystemFont(ofSize: 8.5, weight: .bold)
        badgeLabel.textColor = WorkshopPalette.goldInk
        badgeLabel.alignment = .center

        badgeView.addSubview(badgeLabel)
        button.addSubview(badgeView)

        NSLayoutConstraint.activate([
            badgeView.heightAnchor.constraint(equalToConstant: 13),
            badgeView.widthAnchor.constraint(greaterThanOrEqualToConstant: 13),
            badgeLabel.leadingAnchor.constraint(equalTo: badgeView.leadingAnchor, constant: 3),
            badgeLabel.trailingAnchor.constraint(equalTo: badgeView.trailingAnchor, constant: -3),
            badgeLabel.centerYAnchor.constraint(equalTo: badgeView.centerYAnchor),
        ])
        badgeCompactConstraints = [
            badgeView.topAnchor.constraint(equalTo: button.topAnchor, constant: 0),
            badgeView.trailingAnchor.constraint(equalTo: button.trailingAnchor, constant: 0),
        ]
        badgeExpandedConstraints = [
            badgeView.centerYAnchor.constraint(equalTo: button.centerYAnchor),
            badgeView.trailingAnchor.constraint(equalTo: button.trailingAnchor, constant: -8),
        ]
        if let trailing = tasksRow.trailingLabel {
            tasksTrailingToBadge = trailing.trailingAnchor.constraint(equalTo: badgeView.leadingAnchor, constant: -5)
        }
    }

    @objc private func handleGripClick() {
        setCompactMode(!isCompact, animated: true)
    }

    @objc private func handleBrandClick() {
        dismissPeek()
        onAction(.home)
    }

    @objc private func handleSlotClick(_ sender: NSButton) {
        guard let raw = sender.identifier?.rawValue, let slot = PeekSlot(rawValue: raw) else { return }
        clickSlot(slot)
    }

    @objc private func handleBotClick() {
        guard isPanelVisible else { return }
        peekCloseTimer?.invalidate()
        cancelFadeAndRestore()
        if activeSlot != nil || pinnedSlot != nil {
            dismissPeek()
        }
        onToggleBotQuick?()
    }

    private func targetPanelSize(for edge: DockEdge, visible: NSRect) -> NSSize {
        if isCompact {
            return edge.isHorizontal ? Self.compactHorizontalSize : Self.compactVerticalSize
        }
        if edge.isHorizontal {
            let maxW = max(412, visible.width - Self.edgeInset * 2)
            return NSSize(width: min(Self.expandedHorizontalSize.width, maxW), height: Self.expandedHorizontalSize.height)
        }
        let maxW = max(160, visible.width - Self.edgeInset * 2)
        return NSSize(width: min(Self.expandedVerticalSize.width, maxW), height: Self.expandedVerticalSize.height)
    }

    private func chevronSymbol(for edge: DockEdge) -> String {
        switch (edge, isCompact) {
        case (.left, true), (.right, false): return "chevron.right"
        case (.right, true), (.left, false): return "chevron.left"
        case (.top, true), (.bottom, false): return "chevron.down"
        case (.bottom, true), (.top, false): return "chevron.up"
        }
    }

    private func applyLayout(for edge: DockEdge, targetSize: NSSize) {
        let vertical = !edge.isHorizontal
        let expandedVertical = !isCompact && vertical
        let expandedHorizontal = !isCompact && !vertical

        pillView.isHorizontal = !vertical
        pillView.layer?.cornerRadius = isCompact ? 27 : 24
        stackView.orientation = vertical ? .vertical : .horizontal
        stackView.alignment = vertical ? .centerX : .centerY
        if expandedVertical {
            stackView.edgeInsets = NSEdgeInsets(top: 9, left: 13, bottom: 9, right: 13)
        } else if expandedHorizontal {
            stackView.edgeInsets = NSEdgeInsets(top: 0, left: 12, bottom: 0, right: 12)
        } else if vertical {
            stackView.edgeInsets = NSEdgeInsets(top: 15, left: 0, bottom: 15, right: 0)
        } else {
            stackView.edgeInsets = NSEdgeInsets(top: 0, left: 15, bottom: 0, right: 15)
        }

        let rowW = max(116, targetSize.width - 26)
        let totalGaps = CGFloat(max(0, stackView.arrangedSubviews.count - 1)) * stackView.spacing
        let fixedHorizW: CGFloat = 24 + (expandedHorizontal ? 24 : 17) + 28 + 1 + 28 * 3 + totalGaps
        let roleHorizW = max(48, floor((targetSize.width - fixedHorizW) / 4))

        NSLayoutConstraint.deactivate(gripCompactVertical)
        NSLayoutConstraint.deactivate(gripCompactHorizontal)
        NSLayoutConstraint.deactivate(gripExpandedVertical)
        gripDotsStack.orientation = vertical ? .horizontal : .vertical
        let chevCfg = NSImage.SymbolConfiguration(pointSize: 8.5, weight: .bold)
        let chevImg = NSImage(systemSymbolName: chevronSymbol(for: edge), accessibilityDescription: nil)?.withSymbolConfiguration(chevCfg)
        chevImg?.isTemplate = true
        gripChevron.image = chevImg
        gripChevron.isHidden = isCompact
        statusDot.isHidden = isCompact
        gripButton.toolTip = isCompact ? "拖动移动 · 点击展开" : "拖动移动 · 点击收起"
        gripButton.setAccessibilityLabel(gripButton.toolTip ?? "拖动或折叠侧栏")

        if expandedVertical {
            gripWidth.constant = rowW
            gripHeight.constant = 17
            gripLabel.isHidden = false
            NSLayoutConstraint.activate(gripExpandedVertical)
        } else if vertical {
            gripWidth.constant = 44
            gripHeight.constant = 17
            gripLabel.isHidden = true
            NSLayoutConstraint.activate(gripCompactVertical)
        } else {
            gripWidth.constant = expandedHorizontal ? 24 : 17
            gripHeight.constant = 44
            gripLabel.isHidden = true
            NSLayoutConstraint.activate(gripCompactHorizontal)
        }

        if expandedVertical {
            configureRowMode(brandRow, width: rowW, height: 32, iconSize: 24, iconLeadingOffset: 6, showText: true, showTrailing: false, cornerRadius: 10)
        } else {
            configureRowMode(brandRow, width: 28, height: 28, iconSize: 24, iconLeadingOffset: 0, showText: false, showTrailing: false, cornerRadius: 14)
        }

        var coinRows: [RailRow] = [PeekSlot.lead, .work, .review].compactMap { roleRows[$0] }
        if let bot = botRow {
            coinRows.append(bot)
        }
        for row in coinRows {
            if expandedVertical {
                configureRowMode(row, width: rowW, height: 36, iconSize: 32, iconLeadingOffset: 5, showText: true, showTrailing: false, cornerRadius: 12)
                row.iconBox.layer?.cornerRadius = 16
                row.button.normalBorderWidth = 0
                row.button.litBorderWidth = 1
                row.button.hoverBackgroundColor = WorkshopPalette.utilHover
                row.button.litBackgroundColor = WorkshopPalette.utilHover
            } else if expandedHorizontal {
                let showRoleText = roleHorizW >= 68
                configureRowMode(row, width: roleHorizW, height: 42, iconSize: 30, iconLeadingOffset: 5, showText: showRoleText, showTrailing: false, cornerRadius: 12)
                row.iconBox.layer?.cornerRadius = 15
                row.button.normalBorderWidth = 0
                row.button.litBorderWidth = 1
                row.button.hoverBackgroundColor = WorkshopPalette.utilHover
                row.button.litBackgroundColor = WorkshopPalette.utilHover
            } else {
                configureRowMode(row, width: 34, height: 34, iconSize: 34, iconLeadingOffset: 0, showText: false, showTrailing: false, cornerRadius: 17)
                row.iconBox.layer?.cornerRadius = 17
                row.button.normalBorderWidth = 0
                row.button.litBorderWidth = 0
                row.button.hoverBackgroundColor = .clear
                row.button.litBackgroundColor = .clear
            }
        }

        if expandedVertical {
            sepWidth.constant = max(22, rowW - 12)
            sepHeight.constant = 1
        } else if vertical {
            sepWidth.constant = 22
            sepHeight.constant = 1
        } else {
            sepWidth.constant = 1
            sepHeight.constant = expandedHorizontal ? 24 : 22
        }

        for row in [tasksRow!, quotaRow!, settingsRow!] {
            if expandedVertical {
                configureRowMode(row, width: rowW, height: 28, iconSize: 16, iconLeadingOffset: 9, showText: true, showTrailing: true, cornerRadius: 8)
            } else if vertical {
                configureRowMode(row, width: 30, height: 28, iconSize: 16, iconLeadingOffset: 0, showText: false, showTrailing: false, cornerRadius: 8)
            } else {
                configureRowMode(row, width: 28, height: 30, iconSize: 16, iconLeadingOffset: 0, showText: false, showTrailing: false, cornerRadius: 8)
            }
        }

        currentEdge = edge
        updateSlotHighlights()
        updateTasksTrailingConstraints()
    }

    func effectiveVisibleFrame() -> (visible: NSRect, isReal: Bool) {
        if let visible = WindowGeometry.targetVisibleFrame(for: frame) {
            return (visible, true)
        }
        return (NSRect(x: 0, y: 0, width: 1280, height: 800), false)
    }

    private func placeInitially() {
        let visible = WindowGeometry.initialVisibleFrame() ?? NSRect(x: 0, y: 0, width: 1280, height: 800)
        let size = Self.compactVerticalSize
        let xLow = visible.minX + Self.edgeInset
        let xHigh = visible.maxX - Self.edgeInset - size.width
        let yLow = visible.minY + Self.edgeInset
        let yHigh = visible.maxY - Self.edgeInset - size.height
        let origin = NSPoint(
            x: xLow > xHigh ? floor((xLow + xHigh) / 2) : xHigh,
            y: yLow > yHigh ? floor((yLow + yHigh) / 2) : min(max(visible.midY - size.height / 2, yLow), yHigh)
        )
        let target = NSRect(origin: origin, size: size)
        lastDockedFrame = target
        setFrame(target, display: false)
    }

    @discardableResult
    func dock(to edge: DockEdge, animated: Bool) -> NSRect {
        let visible = effectiveVisibleFrame().visible
        let center = NSPoint(x: frame.midX, y: frame.midY)
        let size = targetPanelSize(for: edge, visible: visible)
        applyLayout(for: edge, targetSize: size)

        let inset = Self.edgeInset
        func clamp(_ value: CGFloat, _ low: CGFloat, _ high: CGFloat) -> CGFloat {
            low > high ? floor((low + high) / 2) : min(max(value, low), high)
        }

        let origin: NSPoint
        switch edge {
        case .left:
            origin = NSPoint(
                x: clamp(visible.minX + inset, visible.minX + inset, visible.maxX - inset - size.width),
                y: clamp(center.y - size.height / 2, visible.minY + inset, visible.maxY - inset - size.height)
            )
        case .right:
            origin = NSPoint(
                x: clamp(visible.maxX - inset - size.width, visible.minX + inset, visible.maxX - inset - size.width),
                y: clamp(center.y - size.height / 2, visible.minY + inset, visible.maxY - inset - size.height)
            )
        case .bottom:
            origin = NSPoint(
                x: clamp(center.x - size.width / 2, visible.minX + inset, visible.maxX - inset - size.width),
                y: clamp(visible.minY + inset, visible.minY + inset, visible.maxY - inset - size.height)
            )
        case .top:
            origin = NSPoint(
                x: clamp(center.x - size.width / 2, visible.minX + inset, visible.maxX - inset - size.width),
                y: clamp(visible.maxY - inset - size.height, visible.minY + inset, visible.maxY - inset - size.height)
            )
        }

        let target = NSRect(origin: origin, size: size)
        lastDockedFrame = target
        let shouldDisplay = !headless && isShown
        if animated && shouldDisplay && !reduceMotion {
            NSAnimationContext.runAnimationGroup { ctx in
                ctx.duration = 0.18
                ctx.timingFunction = CAMediaTimingFunction(name: .easeOut)
                animator().setFrame(target, display: true)
            }
        } else {
            setFrame(target, display: shouldDisplay)
        }
        pillView.layoutSubtreeIfNeeded()
        if shouldDisplay {
            invalidateShadow()
        }
        onGeometryChanged?()
        return target
    }

    @discardableResult
    private func snapToNearestEdge(animated: Bool) -> NSRect {
        let visible = effectiveVisibleFrame().visible
        let center = NSPoint(x: frame.midX, y: frame.midY)
        let candidates: [(CGFloat, DockEdge)] = [
            (center.x - visible.minX, .left),
            (visible.maxX - center.x, .right),
            (center.y - visible.minY, .bottom),
            (visible.maxY - center.y, .top),
        ]
        let edge = candidates.min(by: { $0.0 < $1.0 })?.1 ?? currentEdge
        return dock(to: edge, animated: animated)
    }

    override func mouseEntered(with event: NSEvent) {
        isHovered = true
        peekCloseTimer?.invalidate()
        cancelFadeAndRestore()
    }

    override func mouseMoved(with event: NSEvent) {
        if !isHovered { isHovered = true }
        cancelFadeAndRestore()
    }

    override func mouseExited(with event: NSEvent) {
        isHovered = false
        schedulePeekClose()
        scheduleFadeIfIdle()
    }

    override func sendEvent(_ event: NSEvent) {
        guard event.type == .leftMouseDown else {
            super.sendEvent(event)
            return
        }
        cancelFadeAndRestore()
        let startMouse = NSEvent.mouseLocation
        let startOrigin = frame.origin
        let downPoint = event.locationInWindow
        var didDrag = false
        isDragging = true

        while let next = nextEvent(matching: [.leftMouseDragged, .leftMouseUp]) {
            if next.type == .leftMouseDragged {
                let current = NSEvent.mouseLocation
                let dx = current.x - startMouse.x
                let dy = current.y - startMouse.y
                if !didDrag && hypot(dx, dy) >= 5 {
                    didDrag = true
                    lastDockedFrame = nil
                    dismissPeek()
                    if isBotQuickOpen { onDismissBotQuick?() }
                }
                if didDrag {
                    setFrameOrigin(NSPoint(x: startOrigin.x + dx, y: startOrigin.y + dy))
                }
            } else if next.type == .leftMouseUp {
                break
            }
        }

        isDragging = false
        let finalFrame: NSRect
        if didDrag {
            finalFrame = snapToNearestEdge(animated: true)
        } else {
            if var hit = contentView?.hitTest(downPoint) {
                while true {
                    if let control = hit as? NSControl {
                        if control.isEnabled {
                            control.performClick(nil)
                        }
                        break
                    }
                    guard let parent = hit.superview else { break }
                    hit = parent
                }
            }
            finalFrame = lastDockedFrame ?? frame
        }
        refreshHoverAndScheduleFade(against: finalFrame)
    }

    private func cancelFadeAndRestore() {
        fadeTimer?.invalidate()
        fadeTimer = nil
        if alphaValue < 0.99 {
            if headless || reduceMotion {
                alphaValue = 1.0
            } else {
                NSAnimationContext.runAnimationGroup { ctx in
                    ctx.duration = 0.15
                    animator().alphaValue = 1.0
                }
            }
        }
    }

    private func refreshHoverAndScheduleFade(against rect: NSRect) {
        isHovered = rect.contains(NSEvent.mouseLocation)
        if isHovered {
            cancelFadeAndRestore()
        } else {
            scheduleFadeIfIdle()
        }
    }

    private func scheduleFadeIfIdle() {
        fadeTimer?.invalidate()
        guard !headless, dimWhenIdle, isPanelVisible, !isHovered, !isPeekHovered, !isDragging,
              activeSlot == nil, pinnedSlot == nil, !isBotQuickOpen else {
            return
        }
        fadeTimer = Timer.scheduledTimer(withTimeInterval: Self.idleFadeDelay, repeats: false) { [weak self] _ in
            guard let self = self, self.dimWhenIdle, self.isPanelVisible, !self.isHovered,
                  !self.isPeekHovered, !self.isDragging, self.activeSlot == nil, self.pinnedSlot == nil,
                  !self.isBotQuickOpen else {
                return
            }
            if self.reduceMotion {
                self.alphaValue = Self.idleAlpha
            } else {
                NSAnimationContext.runAnimationGroup { ctx in
                    ctx.duration = 0.25
                    self.animator().alphaValue = Self.idleAlpha
                }
            }
        }
    }
}

private enum BotQuickAction: String {
    case sync, chat, toggle, mode, target, save, off, panel, close, pin, resize, effort, person
}

private struct BotQuickMessage: Equatable {
    let action: BotQuickAction
    let value: String?
    var context: String? = nil

    static func parse(body: Any) -> BotQuickMessage? {
        guard let raw = body as? String,
              let data = raw.data(using: .utf8),
              let obj = (try? JSONSerialization.jsonObject(with: data, options: [])) as? [String: Any],
              let actionRaw = obj["action"] as? String,
              let action = BotQuickAction(rawValue: actionRaw) else {
            return nil
        }
        let parsedValue: String?
        if let rawVal = obj["value"], !(rawVal is NSNull) {
            guard let strVal = rawVal as? String else { return nil }
            parsedValue = strVal
        } else {
            parsedValue = nil
        }
        if action == .pin {
            guard parsedValue == "1" || parsedValue == "0" else { return nil }
        }
        if action == .person || action == .effort { guard let v = parsedValue, v.utf8.count <= 1024 else { return nil } }
        if action == .chat {
            guard let code = parsedValue, code.count == 6,
                  code.allSatisfy({ "23456789ABCDEFGHJKLMNPQRSTUVWXYZ".contains($0) }) else { return nil }
        }
        if action == .resize {
            guard let value = parsedValue, let height = Int(value),
                  (150...540).contains(height), String(height) == value else { return nil }
        }
        if let context = obj["context"], !(context is String) { return nil }
        return BotQuickMessage(action: action, value: parsedValue, context: obj["context"] as? String)
    }

    func serializedCommandJSON() -> String? {
        guard action != .resize else { return nil }
        var dict: [String: String] = ["action": action.rawValue]
        if let context = context { dict["context"] = context }
        if let value = value {
            dict["value"] = value
        }
        guard let data = try? JSONSerialization.data(withJSONObject: dict, options: []) else {
            return nil
        }
        return String(data: data, encoding: .utf8)
    }
}

private func serializeBotStateJSON(_ rawState: Any?) -> String? {
    guard let dict = rawState as? [String: Any],
          JSONSerialization.isValidJSONObject(dict),
          let data = try? JSONSerialization.data(withJSONObject: dict, options: []) else {
        return nil
    }
    return String(data: data, encoding: .utf8)
}

private final class BotQuickWebView: WKWebView {
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool {
        true
    }
}

private final class BotQuickPanel: NSPanel, WKScriptMessageHandler, WKNavigationDelegate, WKUIDelegate {
    static let preferredSize = NSSize(width: 354, height: 530)
    var requestedHeight = BotQuickPanel.preferredSize.height

    private let headless: Bool
    private let resourceURL: URL?
    private let captureTestErrors: Bool
    let containerView = PeekContentView(frame: .zero)
    private(set) var webView: BotQuickWebView!

    private(set) var isShown = false
    private(set) var isPinned = false
    private(set) var isWebLoaded = false
    private(set) var loadFailed = false
    private(set) var loadedRealHTML = false

    private var hasStartedLoad = false
    private var allowInitialLoad = false
    private var initialNavigation: WKNavigation?
    private var pendingStateJSON: String?
    var requestedRoom = ""

    var onRawMessage: ((Any) -> Void)?
    var onShownChanged: ((Bool) -> Void)?

    init(resourceURL: URL?, headless: Bool, captureTestErrors: Bool = false) {
        self.resourceURL = resourceURL
        self.headless = headless
        self.captureTestErrors = captureTestErrors
        super.init(
            contentRect: NSRect(origin: .zero, size: Self.preferredSize),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        appearance = NSAppearance(named: .aqua)
        level = .floating
        collectionBehavior = SidePanel.collectionBehavior(forFloating: true)
        isOpaque = false
        backgroundColor = .clear
        hasShadow = true
        hidesOnDeactivate = false
        isMovableByWindowBackground = false
        isReleasedWhenClosed = false
        becomesKeyOnlyIfNeeded = true

        containerView.frame = NSRect(origin: .zero, size: Self.preferredSize)
        containerView.autoresizingMask = [.width, .height]
        contentView = containerView

        let contentController = WKUserContentController()
        contentController.add(WeakScriptMessageHandler(self), name: "botQuick")
        if captureTestErrors {
            let errHook = """
            window.__botQuickTestErrors = [];
            window.addEventListener('error', e => window.__botQuickTestErrors.push(String(e.message || e.error || 'error')));
            window.addEventListener('unhandledrejection', e => window.__botQuickTestErrors.push(String(e.reason?.message || e.reason || 'rejection')));
            """
            contentController.addUserScript(WKUserScript(source: errHook, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        }

        let config = WKWebViewConfiguration()
        config.userContentController = contentController
        config.websiteDataStore = .nonPersistent()
        config.preferences.javaScriptCanOpenWindowsAutomatically = false
        config.preferences.isFraudulentWebsiteWarningEnabled = false
        config.defaultWebpagePreferences.allowsContentJavaScript = true
        config.mediaTypesRequiringUserActionForPlayback = .all

        let wv = BotQuickWebView(frame: containerView.bounds, configuration: config)
        wv.navigationDelegate = self
        wv.uiDelegate = self
        wv.allowsBackForwardNavigationGestures = false
        wv.allowsMagnification = false
        wv.allowsLinkPreview = false
        wv.autoresizingMask = [.width, .height]
        containerView.addSubview(wv)
        webView = wv
    }

    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }

    static func computeFrame(
        edge: DockEdge,
        anchorRect: NSRect,
        railFrame: NSRect,
        visibleFrame: NSRect,
        requestedHeight: CGFloat = preferredSize.height
    ) -> NSRect {
        let gap: CGFloat = 10
        let margin: CGFloat = 8
        var maxWidth = max(1, visibleFrame.width - margin * 2)
        var maxHeight = max(1, visibleFrame.height - margin * 2)

        if edge.isHorizontal {
            let sideSpace = edge == .top
                ? railFrame.minY - gap - (visibleFrame.minY + margin)
                : (visibleFrame.maxY - margin) - (railFrame.maxY + gap)
            if sideSpace >= 150 {
                maxHeight = min(maxHeight, sideSpace)
            }
        } else {
            let sideSpace = edge == .left
                ? (visibleFrame.maxX - margin) - (railFrame.maxX + gap)
                : railFrame.minX - gap - (visibleFrame.minX + margin)
            if sideSpace >= preferredSize.width {
                maxWidth = min(maxWidth, sideSpace)
            }
        }

        let width = min(preferredSize.width, maxWidth)
        let height = min(requestedHeight, maxHeight)

        func clamp(_ value: CGFloat, _ low: CGFloat, _ high: CGFloat) -> CGFloat {
            low > high ? floor((low + high) / 2) : min(max(value, low), high)
        }

        let originX: CGFloat
        let originY: CGFloat
        if edge.isHorizontal {
            originX = clamp(
                anchorRect.midX - width / 2,
                visibleFrame.minX + margin,
                visibleFrame.maxX - margin - width
            )
            originY = edge == .top
                ? clamp(railFrame.minY - gap - height, visibleFrame.minY + margin, visibleFrame.maxY - margin - height)
                : clamp(railFrame.maxY + gap, visibleFrame.minY + margin, visibleFrame.maxY - margin - height)
        } else {
            originX = edge == .left
                ? clamp(railFrame.maxX + gap, visibleFrame.minX + margin, visibleFrame.maxX - margin - width)
                : clamp(railFrame.minX - gap - width, visibleFrame.minX + margin, visibleFrame.maxX - margin - width)
            originY = clamp(
                anchorRect.midY - height / 2,
                visibleFrame.minY + margin,
                visibleFrame.maxY - margin - height
            )
        }

        return NSRect(x: originX, y: originY, width: width, height: height)
    }

    func setPinned(_ pinned: Bool) {
        isPinned = pinned
        syncPinIfLoaded()
    }

    private func syncPinIfLoaded() {
        guard isWebLoaded else { return }
        webView.callAsyncJavaScript(
            "if (typeof window.botSetPinned === 'function') window.botSetPinned(pinned, room);",
            arguments: ["pinned": isPinned, "room": requestedRoom], in: nil, in: .page, completionHandler: nil
        )
    }

    func ensureLoadedIfNeeded() {
        guard !hasStartedLoad || loadFailed else { return }
        loadHTML()
    }

    func loadHTML() {
        hasStartedLoad = true
        isWebLoaded = false
        loadFailed = false
        loadedRealHTML = false
        let htmlURL = resourceURL?.appendingPathComponent("bot-quick.html").standardizedFileURL
        if let url = htmlURL, let html = try? String(contentsOf: url, encoding: .utf8) {
            loadedRealHTML = true
            allowInitialLoad = true
            initialNavigation = webView.loadHTMLString(html, baseURL: nil)
            return
        }
        loadFailed = true
        let fallbackHTML = "<!doctype html><meta charset=\"utf-8\"><body style=\"margin:0;padding:18px;font:13px -apple-system,sans-serif;background:#FFFAF0;color:#6A5949\">暂未找到 bot-quick.html</body>"
        allowInitialLoad = true
        initialNavigation = webView.loadHTMLString(fallbackHTML, baseURL: nil)
    }

    func showPanel(
        edge: DockEdge,
        anchorRect: NSRect,
        railFrame: NSRect,
        railWindowNumber: Int,
        railIsFloating: Bool,
        visibleFrame: NSRect
    ) {
        ensureLoadedIfNeeded()
        let wasShown = isShown
        isShown = true
        repositionIfShown(edge: edge, anchorRect: anchorRect, railFrame: railFrame,
                          railWindowNumber: railWindowNumber, railIsFloating: railIsFloating,
                          visibleFrame: visibleFrame)
        if !wasShown { onShownChanged?(true) }
        flushPendingStateIfPossible()
    }

    func repositionIfShown(
        edge: DockEdge,
        anchorRect: NSRect,
        railFrame: NSRect,
        railWindowNumber: Int,
        railIsFloating: Bool,
        visibleFrame: NSRect
    ) {
        guard isShown else { return }
        let targetFrame = Self.computeFrame(
            edge: edge,
            anchorRect: anchorRect,
            railFrame: railFrame,
            visibleFrame: visibleFrame,
            requestedHeight: requestedHeight
        )
        collectionBehavior = SidePanel.collectionBehavior(forFloating: railIsFloating)
        level = SidePanel.windowLevel(forFloating: railIsFloating)
        setFrame(targetFrame, display: !headless)
        containerView.layoutSubtreeIfNeeded()
        if !headless {
            if railIsFloating { orderFrontRegardless() } else { orderFront(nil) }
            if railWindowNumber > 0 {
                order(.above, relativeTo: railWindowNumber)
            }
            invalidateShadow()
        }
    }

    func hidePanel() {
        let wasShown = isShown
        isShown = false
        requestedRoom = ""
        syncPinIfLoaded()
        if !headless {
            orderOut(nil)
        }
        if wasShown {
            onShownChanged?(false)
        }
    }

    func deliverBotState(json: String) {
        pendingStateJSON = json
        flushPendingStateIfPossible()
    }

    func flushPendingStateIfPossible() {
        guard isWebLoaded, let json = pendingStateJSON else { return }
        webView.callAsyncJavaScript(
            "if (typeof window.botSync === 'function') { window.botSync(JSON.parse(json)); return true; } return false;",
            arguments: ["json": json],
            in: nil,
            in: .page
        ) { [weak self] result in
            guard let self = self else { return }
            if case .success(let val) = result, extractBool(val) == true {
                if self.pendingStateJSON == json {
                    self.pendingStateJSON = nil
                }
            }
        }
    }

    func teardown() {
        hidePanel()
        webView.navigationDelegate = nil
        webView.uiDelegate = nil
        webView.configuration.userContentController.removeScriptMessageHandler(forName: "botQuick")
    }

    // MARK: - WKScriptMessageHandler

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.name == "botQuick",
              message.webView === webView,
              message.frameInfo.isMainFrame else {
            return
        }
        onRawMessage?(message.body)
    }

    // MARK: - WKNavigationDelegate

    func webView(
        _ webView: WKWebView,
        decidePolicyFor navigationAction: WKNavigationAction,
        decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
    ) {
        if navigationAction.shouldPerformDownload {
            decisionHandler(.cancel)
            return
        }
        guard webView === self.webView,
              navigationAction.targetFrame?.isMainFrame == true,
              let urlStr = navigationAction.request.url?.absoluteString else {
            decisionHandler(.cancel)
            return
        }
        if allowInitialLoad && navigationAction.navigationType == .other && urlStr == "about:blank" {
            allowInitialLoad = false
            decisionHandler(.allow)
            return
        }
        if urlStr.hasPrefix("about:blank#") {
            decisionHandler(.allow)
            return
        }
        decisionHandler(.cancel)
    }

    func webView(
        _ webView: WKWebView,
        decidePolicyFor navigationResponse: WKNavigationResponse,
        decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void
    ) {
        guard webView === self.webView,
              navigationResponse.isForMainFrame,
              navigationResponse.canShowMIMEType,
              let urlStr = navigationResponse.response.url?.absoluteString,
              (urlStr == "about:blank" || urlStr.hasPrefix("about:blank#")) else {
            decisionHandler(.cancel)
            return
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        allowInitialLoad = false
        if navigation === initialNavigation {
            initialNavigation = nil
        }
        isWebLoaded = true
        syncPinIfLoaded()
        flushPendingStateIfPossible()
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        guard navigation === initialNavigation else { return }
        allowInitialLoad = false
        initialNavigation = nil
        isWebLoaded = false
        loadFailed = true
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        guard navigation === initialNavigation else { return }
        allowInitialLoad = false
        initialNavigation = nil
        isWebLoaded = false
        loadFailed = true
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        isWebLoaded = false
        hasStartedLoad = false
        if isShown {
            loadHTML()
        }
    }

    // MARK: - WKUIDelegate

    func webView(
        _ webView: WKWebView,
        createWebViewWith configuration: WKWebViewConfiguration,
        for navigationAction: WKNavigationAction,
        windowFeatures: WKWindowFeatures
    ) -> WKWebView? {
        nil
    }

    func webView(
        _ webView: WKWebView,
        runOpenPanelWith parameters: WKOpenPanelParameters,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping ([URL]?) -> Void
    ) {
        completionHandler(nil)
    }

    func webView(
        _ webView: WKWebView,
        runJavaScriptAlertPanelWithMessage message: String,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping () -> Void
    ) {
        completionHandler()
    }

    func webView(
        _ webView: WKWebView,
        runJavaScriptConfirmPanelWithMessage message: String,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping (Bool) -> Void
    ) {
        completionHandler(false)
    }

    func webView(
        _ webView: WKWebView,
        runJavaScriptTextInputPanelWithPrompt prompt: String,
        defaultText: String?,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping (String?) -> Void
    ) {
        completionHandler(nil)
    }
}

private final class BeaverPanelWindow:NSWindow {
    var buttons:[NSRect]=[]
    var headerHeight:CGFloat=0
    override func sendEvent(_ e:NSEvent) {
        if e.type == .leftMouseDown, attachedSheet == nil, let v=contentView {
            let local=v.convert(e.locationInWindow,from:nil)
            let pt=CGPoint(x:local.x,y:v.isFlipped ? local.y:v.bounds.height-local.y)
            if pt.y >= 4 && pt.y < headerHeight && pt.x >= 81 && pt.x < v.bounds.width-6 && !buttons.contains(where:{$0.insetBy(dx:-2,dy:-1).contains(pt)}) {
                if e.clickCount == 2 { performZoom(nil) } else { performDrag(with:e) }
                return
            }
        }
        super.sendEvent(e)
    }
}

private final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate, NSMenuDelegate,
    WKScriptMessageHandler, WKNavigationDelegate, WKUIDelegate
{
    private let isolatedTest = CommandLine.arguments.dropFirst().contains("--self-test")
    private let checkStartup = CommandLine.arguments.dropFirst().contains("--check-startup")
    private var isSelfTest: Bool { isolatedTest || checkStartup }
    private var startupTools: [String] = []
    private let bridgeQueue = DispatchQueue(label: "beaver.workshop.python.bridge", qos: .userInitiated)
    private let ioQueue = DispatchQueue(label: "beaver.workshop.python.io", qos: .userInitiated, attributes: .concurrent)
    private let processLock = NSLock()
    private var activeProcess: Process?

    private var resourceURL: URL?
    private var dataDirURL: URL!
    private var mainWindow: NSWindow!
    private var webView: WKWebView!
    private var statusItem: NSStatusItem?
    private var statusInfoItem: NSMenuItem?
    private var tempFrontItem: NSMenuItem?
    private var toggleSideItem: NSMenuItem?
    private var toggleCompactItem: NSMenuItem?
    private var toggleTopItem: NSMenuItem?
    private var toggleDesktopItem: NSMenuItem?
    private var expiryItem: NSMenuItem?
    private var refreshItem: NSMenuItem?
    private var togglePauseItem: NSMenuItem?
    private var sidePanel: SidePanel?
    private var botQuickPanel: BotQuickPanel?
    private var lastBotStateJSON: String?
    private var pendingBotCommandJSONs: [String] = []
    private var localKeyMonitor: Any?
    private var localMouseMonitor: Any?
    private var globalMouseMonitor: Any?
    private var globalEscapeMonitor: Any?
    private var botCloseTimer: Timer?

    private var allowInitialLoad = false
    private var initialNavigation: WKNavigation?
    private var isWebReady = false
    private var webLoadFailed = false
    private var allowImmediateTerminate = false
    private var isPauseExiting = false
    private var isDispatchingWebQuit = false
    private var webQuitLocked = false
    private var isTerminating = false
    private var hideMainWindowAfterExitFullScreen = false
    private var quitPending = false
    private var quitBlockStarted = false
    private var quitGeneration: UInt64 = 0
    private var lastQuitPauseUptime: TimeInterval = 0
    #if BEAVER_TESTING
    var testHooks = BeaverAppTestHooks()
    #endif
    private var isPaused = false
    private var runningTaskCount = 0
    private var pendingTaskCount = 0
    private var pendingAction: NativeAction?
    private var snapshot = WorkshopSnapshot()

    private var selfTestTimer: Timer?
    private var selfTestActivity: NSObjectProtocol?
    private var selfTestStage = "initializing"
    private var selfTestStarted = false
    private var selfTestFinished = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        if checkStartup && isolatedTest {
            finishSelfTest(success: false, message: "--check-startup 不能与 --self-test 合用")
            return
        }
        do { try openPreview() } catch {
            FileHandle.standardError.write(Data(("无法打开独立候选目录 " + error.localizedDescription + "\n").utf8))
            if !CommandLine.arguments.contains("--v3-check") {
                let a = NSAlert()
                a.messageText = "无法打开独立候选目录"
                a.informativeText = "请检查同版是否已经打开，或资料目录是否可用。原资料已保留。"
                a.runModal()
            }
            exit(2)
        }
        resourceURL = Bundle.main.resourceURL?.standardizedFileURL


        if isSelfTest {
            NSApp.setActivationPolicy(.accessory)
            selfTestActivity = ProcessInfo.processInfo.beginActivity(
                options: [.userInitiatedAllowingIdleSystemSleep, .latencyCritical],
                reason: "beaver-self-test"
            )
            startSelfTestTimeout()
        } else {
            NSApp.setActivationPolicy(.regular)
            setupMainMenu()
        }

        setupMainWindowAndWebView()

        if !isSelfTest {
            setupStatusItem()
            let panel = SidePanel(
                resourceURL: resourceURL,
                headless: false,
                onAction: { [weak self] action in self?.handleNativeUIAction(action) },
                onLayerChanged: { [weak self] in
                    guard let self = self, !self.isTerminating else { return }
                    self.repositionBotQuickIfShown()
                    self.refreshStatusUI()
                }
            )
            wireSidePanelBotCallbacks(panel)
            sidePanel = panel
            installDismissMonitors()
            NotificationCenter.default.addObserver(
                self,
                selector: #selector(handleScreenChange),
                name: NSApplication.didChangeScreenParametersNotification,
                object: nil
            )
            NotificationCenter.default.addObserver(
                self,
                selector: #selector(handleAppDidResignActive),
                name: NSApplication.didResignActiveNotification,
                object: nil
            )
            NSWorkspace.shared.notificationCenter.addObserver(
                self,
                selector: #selector(handleActiveSpaceChange),
                name: NSWorkspace.activeSpaceDidChangeNotification,
                object: nil
            )
            refreshStatusUI()
            showMainWindow()
            sidePanel?.showAndScheduleFade()
        }

        loadPanelHTML()
        if let probe = probeRoot { runPreviewProbe(probe) }
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        false
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if !isSelfTest && mainWindow != nil {
            if !flag || !isMainWindowCurrentlyVisible() || isMainWindowCurrentlyMiniaturized() {
                showMainWindow()
            } else {
                ensureMainWindowOnScreen()
            }
        }
        return true
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if mainWindow == nil { return .terminateNow }
        if allowImmediateTerminate || isSelfTest {
            terminateActiveProcess()
            return .terminateNow
        }
        if isPauseExiting || isDispatchingWebQuit {
            return .terminateCancel
        }
        requestQuit()
        return .terminateCancel
    }

    func applicationWillTerminate(_ notification: Notification) {
        isTerminating = true
        selfTestTimer?.invalidate()
        selfTestTimer = nil
        NotificationCenter.default.removeObserver(self)
        NSWorkspace.shared.notificationCenter.removeObserver(self)
        removeDismissMonitors()
        teardownBotQuick()
        sidePanel?.hidePanel()
        if let item = statusItem {
            NSStatusBar.system.removeStatusItem(item)
            statusItem = nil
        }
        webView?.configuration.userContentController.removeScriptMessageHandler(forName: "beaver")
        terminateActiveProcess()
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        if sender === mainWindow {
            hideMainWindow()
            return false
        }
        if let quick = botQuickPanel, sender === quick {
            hideBotQuick()
            return false
        }
        return true
    }

    func windowDidExitFullScreen(_ notification: Notification) {
        guard (notification.object as? NSWindow) === mainWindow else { return }
        if hideMainWindowAfterExitFullScreen {
            hideMainWindowAfterExitFullScreen = false
            orderOutMainWindow()
        } else {
            ensureMainWindowOnScreen()
        }
        sidePanel?.handleActiveSpaceChanged()
    }

    func windowDidFailToExitFullScreen(_ window: NSWindow) {
        guard window === mainWindow else { return }
        hideMainWindowAfterExitFullScreen = false
    }

    func windowDidDeminiaturize(_ notification: Notification) {
        guard (notification.object as? NSWindow) === mainWindow else { return }
        ensureMainWindowOnScreen()
    }

    func menuWillOpen(_ menu: NSMenu) {
        refreshStatusUI()
    }

    private var instanceFD: Int32 = -1
    private var chatProcess: Process?
    private var probeRoot: URL?
    private func openPreview() throws {
        let fm=FileManager.default
        let args=CommandLine.arguments
        let base: URL
        if args.count == 3 && args[1] == "--v3-check" {
            base=URL(fileURLWithPath:args[2],isDirectory:true).standardizedFileURL
            guard args[2].hasPrefix("/"), !fm.fileExists(atPath:base.path), base.resolvingSymlinksInPath().path==base.path else { throw CocoaError(.fileWriteFileExists) }
            probeRoot=base
        } else {
            let parent=Bundle.main.bundleURL.deletingLastPathComponent()
            let install=parent.deletingLastPathComponent()
            if parent.lastPathComponent=="程序" && fm.fileExists(atPath:install.appendingPathComponent(".beaver-isolated").path) {
                guard try Data(contentsOf:install.appendingPathComponent(".beaver-isolated"))==Data("BeaverWorkshop-isolated-v1".utf8) else {throw CocoaError(.fileReadCorruptFile)}
                base=install.appendingPathComponent("资料",isDirectory:true)
            } else {
                base=fm.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/BeaverWorkshop.V3Preview4",isDirectory:true)
            }
        }
        let marker=base.appendingPathComponent(".v3-preview")
        guard base.resolvingSymlinksInPath().path == base.path else {throw CocoaError(.fileWriteNoPermission)}
        if !fm.fileExists(atPath:base.path) {
            try fm.createDirectory(at:base,withIntermediateDirectories:true,attributes:[.posixPermissions:0o700])
            try Data("beaver-v3-mac-2".utf8).write(to:marker,options:.withoutOverwriting)
        }
        guard marker.resolvingSymlinksInPath().path == marker.path, try Data(contentsOf:marker)==Data("beaver-v3-mac-2".utf8) else {throw CocoaError(.fileReadCorruptFile)}
        instanceFD=open(marker.path,O_RDWR|O_NOFOLLOW)
        guard instanceFD>=0, flock(instanceFD,LOCK_EX|LOCK_NB)==0 else {throw CocoaError(.fileLocking)}
        _ = fcntl(instanceFD,F_SETFD,FD_CLOEXEC)
        dataDirURL=base.appendingPathComponent("工坊数据",isDirectory:true)
        guard dataDirURL.resolvingSymlinksInPath().path==dataDirURL.path else {throw CocoaError(.fileWriteNoPermission)}
        try fm.createDirectory(at:dataDirURL,withIntermediateDirectories:true,attributes:[.posixPermissions:0o700])
    }
    private func openPreviewChat() {
        guard let resourceURL = resourceURL else { return }
        if let p=chatProcess,p.isRunning {
            if let raw=try? String(contentsOf:dataDirURL.appendingPathComponent("协作/原聊天/pid"),encoding:.utf8),let pid=Int32(raw),let app=NSRunningApplication(processIdentifier:pid), app.bundleIdentifier=="com.openai.codex" { app.activate() }
            return
        }
        let p=Process()
        p.executableURL=resourceURL.appendingPathComponent("runtime/bin/python3.12")
        p.arguments=["-I","-B",resourceURL.appendingPathComponent("v3/Mac/chat.py").path,dataDirURL.appendingPathComponent("协作").path]
        p.environment=["PATH":"/usr/bin:/bin:/usr/sbin:/sbin","HOME":NSHomeDirectory(),"TMPDIR":dataDirURL.path,"LANG":"en_US.UTF-8"]
        if probeRoot != nil {p.environment?["BEAVER_UI_CHECK"]="1"}
        p.currentDirectoryURL=dataDirURL
        p.terminationHandler={ [weak self] proc in
            if proc.terminationStatus != 0 { DispatchQueue.main.async { self?.webView.evaluateJavaScript("toast('原聊天未能启动，请核对本机 Codex 版本和候选资料。')",completionHandler:nil) } }
        }
        do {try p.run(); chatProcess=p} catch {webView.evaluateJavaScript("toast('未找到原聊天运行环境')",completionHandler:nil)}
    }

    private func setupMainMenu() {
        let mainMenu = NSMenu()

        let appMenuItem = NSMenuItem()
        let appMenu = NSMenu()
        let openItem = NSMenuItem(title: "打开主窗", action: #selector(openMainWindowMenu), keyEquivalent: "")
        openItem.target = self
        appMenu.addItem(openItem)
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "隐藏 河狸工坊", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        let hideOthers = NSMenuItem(
            title: "隐藏其他",
            action: #selector(NSApplication.hideOtherApplications(_:)),
            keyEquivalent: "h"
        )
        hideOthers.keyEquivalentModifierMask = [.command, .option]
        appMenu.addItem(hideOthers)
        appMenu.addItem(withTitle: "全部显示", action: #selector(NSApplication.unhideAllApplications(_:)), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "退出 河狸工坊", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appMenuItem.submenu = appMenu
        mainMenu.addItem(appMenuItem)

        let editMenuItem = NSMenuItem()
        let editMenu = NSMenu(title: "编辑")
        editMenu.addItem(withTitle: "撤销", action: Selector(("undo:")), keyEquivalent: "z")
        let redo = NSMenuItem(title: "重做", action: Selector(("redo:")), keyEquivalent: "z")
        redo.keyEquivalentModifierMask = [.command, .shift]
        editMenu.addItem(redo)
        editMenu.addItem(.separator())
        editMenu.addItem(withTitle: "剪切", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "拷贝", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "粘贴", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        let pastePlain = NSMenuItem(
            title: "粘贴并匹配样式",
            action: #selector(NSTextView.pasteAsPlainText(_:)),
            keyEquivalent: "v"
        )
        pastePlain.keyEquivalentModifierMask = [.command, .option, .shift]
        editMenu.addItem(pastePlain)
        editMenu.addItem(withTitle: "删除", action: #selector(NSText.delete(_:)), keyEquivalent: "")
        editMenu.addItem(withTitle: "全选", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editMenuItem.submenu = editMenu
        mainMenu.addItem(editMenuItem)

        let windowMenuItem = NSMenuItem()
        let windowMenu = NSMenu(title: "窗口")
        windowMenu.addItem(withTitle: "关闭窗口", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        windowMenu.addItem(withTitle: "最小化", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        windowMenu.addItem(withTitle: "缩放", action: #selector(NSWindow.performZoom(_:)), keyEquivalent: "")
        windowMenuItem.submenu = windowMenu
        mainMenu.addItem(windowMenuItem)

        NSApp.mainMenu = mainMenu
        NSApp.windowsMenu = windowMenu
    }

    private func setupMainWindowAndWebView() {
        let contentController = WKUserContentController()
        contentController.add(WeakScriptMessageHandler(self), name: "beaver")
        if isSelfTest {
            let errHook = """
            window.__beaverTestErrors = [];
            window.addEventListener('error', e => window.__beaverTestErrors.push(String(e.message || e.error || 'error')));
            window.addEventListener('unhandledrejection', e => window.__beaverTestErrors.push(String(e.reason?.message || e.reason || 'rejection')));
            """
            contentController.addUserScript(WKUserScript(source: errHook, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        }

        let config = WKWebViewConfiguration()
        config.userContentController = contentController
        config.websiteDataStore = .nonPersistent()
        config.preferences.javaScriptCanOpenWindowsAutomatically = false
        config.preferences.isFraudulentWebsiteWarningEnabled = false
        config.defaultWebpagePreferences.allowsContentJavaScript = true
        config.mediaTypesRequiringUserActionForPlayback = .all

        let rect = NSRect(x: 0, y: 0, width: 1000, height: 750)
        let wv = WKWebView(frame: rect, configuration: config)
        wv.navigationDelegate = self
        wv.uiDelegate = self
        wv.allowsBackForwardNavigationGestures = false
        wv.allowsMagnification = false
        wv.allowsLinkPreview = false
        wv.autoresizingMask = [.width, .height]
        webView = wv

        let win = BeaverPanelWindow(
            contentRect: rect,
            styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
            backing: .buffered,
            defer: false
        )
        win.titleVisibility = .hidden
        win.titlebarAppearsTransparent = true
        win.titlebarSeparatorStyle = .none
        win.isMovableByWindowBackground = false
        win.title = "河狸工坊"
        win.minSize = NSSize(width: 800, height: 560)
        win.isReleasedWhenClosed = false
        win.delegate = self
        win.contentView = wv
        win.center()
        mainWindow = win
    }

    private func makeStatusMenu() -> NSMenu {
        let menu = NSMenu()
        menu.autoenablesItems = false
        menu.delegate = self

        let info = NSMenuItem(title: "状态：读取中…", action: nil, keyEquivalent: "")
        info.isEnabled = false
        menu.addItem(info)
        menu.addItem(.separator())

        let openItem = NSMenuItem(title: "打开主窗", action: #selector(openMainWindowMenu), keyEquivalent: "")
        openItem.target = self
        menu.addItem(openItem)

        let frontItem = NSMenuItem(title: "临时前置", action: #selector(toggleTempFrontMenu), keyEquivalent: "")
        frontItem.target = self
        menu.addItem(frontItem)

        let sideItem = NSMenuItem(title: "隐藏侧栏", action: #selector(toggleSidePanelMenu), keyEquivalent: "")
        sideItem.target = self
        menu.addItem(sideItem)

        let compactItem = NSMenuItem(title: "展开侧栏", action: #selector(toggleCompactMenu), keyEquivalent: "")
        compactItem.target = self
        menu.addItem(compactItem)

        let topItem = NSMenuItem(title: "侧栏置顶", action: #selector(setAlwaysOnTopMenu), keyEquivalent: "")
        topItem.target = self
        topItem.state = (sidePanel?.alwaysOnTop ?? true) ? .on : .off
        menu.addItem(topItem)

        let desktopItem = NSMenuItem(title: "贴在桌面", action: #selector(setDesktopLayerMenu), keyEquivalent: "")
        desktopItem.target = self
        desktopItem.state = (sidePanel?.alwaysOnTop ?? true) ? .off : .on
        menu.addItem(desktopItem)

        menu.addItem(.separator())

        let expiry = NSMenuItem(title: "设置 Gemini 会员到期日", action: #selector(openExpiryMenu), keyEquivalent: "")
        expiry.target = self
        menu.addItem(expiry)

        let refresh = NSMenuItem(title: "立即刷新", action: #selector(refreshMenu), keyEquivalent: "")
        refresh.target = self
        menu.addItem(refresh)

        let pauseItem = NSMenuItem(title: "暂停新单", action: #selector(togglePauseMenu), keyEquivalent: "")
        pauseItem.target = self
        menu.addItem(pauseItem)

        menu.addItem(.separator())

        let quitItem = NSMenuItem(title: "退出工坊", action: #selector(quitMenu), keyEquivalent: "")
        quitItem.target = self
        menu.addItem(quitItem)

        statusInfoItem = info
        tempFrontItem = frontItem
        toggleSideItem = sideItem
        toggleCompactItem = compactItem
        toggleTopItem = topItem
        toggleDesktopItem = desktopItem
        expiryItem = expiry
        refreshItem = refresh
        togglePauseItem = pauseItem
        return menu
    }

    private func setupStatusItem() {
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        if let button = item.button {
            if let img = makeStatusBarImage(from: resourceURL?.appendingPathComponent("Brand.png")) {
                button.image = img
            } else if let sym = NSImage(systemSymbolName: "tray.full", accessibilityDescription: "河狸工坊") {
                sym.isTemplate = true
                button.image = sym
            } else {
                button.title = "狸"
            }
            button.toolTip = "河狸工坊"
        }

        item.menu = makeStatusMenu()
        statusItem = item
    }

    private func installDismissMonitors() {
        guard !isSelfTest else { return }
        localKeyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] event in
            if event.keyCode == 53 {
                if let quick = self?.botQuickPanel, quick.isShown {
                    self?.hideBotQuick()
                    return nil
                }
                if self?.sidePanel?.handleEscape() == true {
                    return nil
                }
            }
            return event
        }
        localMouseMonitor = NSEvent.addLocalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown]) { [weak self] event in
            if let panel = self?.sidePanel, panel.activeSlot != nil {
                if event.window !== panel && event.window !== panel.peekWindow {
                    panel.dismissPeek()
                }
            }
            if let quick = self?.botQuickPanel, quick.isShown, !quick.isPinned {
                if let win = event.window,
                   (win === self?.mainWindow || win === self?.sidePanel?.peekWindow) {
                    self?.hideBotQuick()
                }
            }
            return event
        }
        globalMouseMonitor = NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown]) { [weak self] _ in
            let loc = NSEvent.mouseLocation
            if let panel = self?.sidePanel, panel.activeSlot != nil {
                if !panel.containsScreenPoint(loc) {
                    panel.dismissPeek()
                }
            }
            if let quick = self?.botQuickPanel, quick.isShown, !quick.isPinned {
                let inQuick = quick.frame.contains(loc)
                let inRail = (self?.sidePanel?.isPanelVisible == true) && (self?.sidePanel?.frame.contains(loc) == true)
                if !inQuick && !inRail {
                    self?.hideBotQuick()
                }
            }
        }
    }

    private func removeDismissMonitors() {
        if let m = localKeyMonitor { NSEvent.removeMonitor(m); localKeyMonitor = nil }
        if let m = localMouseMonitor { NSEvent.removeMonitor(m); localMouseMonitor = nil }
        if let m = globalEscapeMonitor { NSEvent.removeMonitor(m); globalEscapeMonitor = nil }
        if let m = globalMouseMonitor { NSEvent.removeMonitor(m); globalMouseMonitor = nil }
    }

    private func loadPanelHTML() {
        selfTestStage = "loading panel.html"
        webLoadFailed = false
        isWebReady = false
        webQuitLocked = false
        guard let resURL = resourceURL else {
            handleLoadFailure("Bundle.main.resourceURL is nil")
            return
        }
        let htmlURL = resURL.appendingPathComponent("panel.html").standardizedFileURL
        do {
            let html = try String(contentsOf: htmlURL, encoding: .utf8)
            allowInitialLoad = true
            initialNavigation = webView.loadHTMLString(html, baseURL: nil)
        } catch {
            handleLoadFailure("无法读取 panel.html: \(error.localizedDescription)")
        }
    }

    private func presentLoadFailureAlert(reason: String) -> Bool {
        #if BEAVER_TESTING
        if let hook = testHooks.onLoadFailureAlert {
            return hook(reason)
        }
        if testHooks.headless {
            return false
        }
        #endif
        let alert = NSAlert()
        alert.alertStyle = .critical
        alert.messageText = "无法加载界面"
        alert.informativeText = reason
        alert.addButton(withTitle: "暂停新单并退出")
        alert.addButton(withTitle: "取消")
        return alert.runModal() == .alertFirstButtonReturn
    }

    private func presentQuitConfirmAlert() -> Bool {
        #if BEAVER_TESTING
        if let hook = testHooks.confirmExit {
            return hook()
        }
        if testHooks.headless {
            return false
        }
        #endif
        let confirm = NSAlert()
        confirm.messageText = "页面不可用，暂停新单并退出工坊？"
        confirm.informativeText = "未保存的修改会丢失。在途任务可能继续。"
        confirm.addButton(withTitle: "确认退出")
        confirm.addButton(withTitle: "取消")
        return confirm.runModal() == .alertFirstButtonReturn
    }

    private func presentQuitFailureAlert() {
        #if BEAVER_TESTING
        if let hook = testHooks.onQuitFailureAlert {
            hook()
            return
        }
        if testHooks.headless {
            return
        }
        #endif
        let alert = NSAlert()
        alert.messageText = "未能确认新单已暂停，工坊仍在运行"
        alert.informativeText = "请核对数据目录和运行环境后重试退出。"
        alert.runModal()
    }

    private func handleLoadFailure(_ reason: String) {
        webLoadFailed = true
        isWebReady = false
        pendingAction = nil
        pendingBotCommandJSONs.removeAll()
        if isSelfTest {
            finishSelfTest(success: false, message: reason)
        } else if !isPauseExiting && !allowImmediateTerminate {
            activateApp()
            if presentLoadFailureAlert(reason: reason) {
                pauseAndTerminate(confirmed: true)
            }
        }
    }

    private func refreshStatusUI() {
        snapshot.paused = isPaused
        let run = snapshot.runningCount ?? runningTaskCount
        let pend = snapshot.pendingCount ?? pendingTaskCount
        if snapshot.loaded {
            let stateText = isPaused ? "已暂停" : "运行中"
            statusInfoItem?.title = "状态：\(stateText) · 运行 \(run) · 待处理 \(pend)"
            statusItem?.button?.toolTip = "河狸工坊（\(stateText)，运行 \(run)，待处理 \(pend)）"
        } else {
            statusInfoItem?.title = "状态：读取中…"
            statusItem?.button?.toolTip = "河狸工坊（读取中）"
        }
        let panelVisible = sidePanel?.isPanelVisible == true
        let alwaysOnTop = sidePanel?.alwaysOnTop ?? true
        let isTempFront = sidePanel?.isTempFront == true
        let isCompact = sidePanel?.isCompact ?? true

        tempFrontItem?.title = (!alwaysOnTop && isTempFront && panelVisible) ? "回桌面层" : "临时前置"
        tempFrontItem?.isEnabled = !alwaysOnTop || !panelVisible
        tempFrontItem?.toolTip = (alwaysOnTop && panelVisible) ? "当前已置顶" : nil
        toggleSideItem?.title = panelVisible ? "隐藏侧栏" : "显示侧栏"
        toggleCompactItem?.title = isCompact ? "展开侧栏" : "收起侧栏"
        toggleTopItem?.state = alwaysOnTop ? .on : .off
        toggleDesktopItem?.state = alwaysOnTop ? .off : .on
        togglePauseItem?.title = isPaused ? "恢复新单" : "暂停新单"
        sidePanel?.updateSnapshot(snapshot, notifyChange: !isSelfTest)
    }

    private func activateApp() {
        guard !isSelfTest else { return }
        #if BEAVER_TESTING
        if testHooks.headless {
            testHooks.onActivateApp?()
            return
        }
        #endif
        if #available(macOS 14.0, *) {
            NSApp.activate()
        } else {
            NSApp.activate(ignoringOtherApps: true)
        }
    }

    private func isMainWindowCurrentlyVisible() -> Bool {
        #if BEAVER_TESTING
        if let hook = testHooks.isMainWindowVisible {
            return hook()
        }
        #endif
        return mainWindow?.isVisible == true
    }

    private func isMainWindowCurrentlyMiniaturized() -> Bool {
        #if BEAVER_TESTING
        if let hook = testHooks.isMainWindowMiniaturized {
            return hook()
        }
        #endif
        return mainWindow?.isMiniaturized == true
    }

    private func isMainWindowCurrentlyFullScreen() -> Bool {
        #if BEAVER_TESTING
        if let hook = testHooks.isMainWindowFullScreen {
            return hook()
        }
        #endif
        return mainWindow?.styleMask.contains(.fullScreen) == true
    }

    private func currentMainWindowFrame() -> NSRect {
        #if BEAVER_TESTING
        if let hook = testHooks.getMainWindowFrame {
            return hook()
        }
        #endif
        return mainWindow.frame
    }

    private func applyMainWindowFrame(_ rect: NSRect, display: Bool) {
        #if BEAVER_TESTING
        if let hook = testHooks.setMainWindowFrame {
            hook(rect)
            return
        }
        if testHooks.headless {
            mainWindow.setFrame(rect, display: false)
            return
        }
        #endif
        mainWindow.setFrame(rect, display: display)
    }

    private func orderOutMainWindow() {
        #if BEAVER_TESTING
        if testHooks.headless {
            testHooks.onHideMainWindow?()
            return
        }
        #endif
        mainWindow.orderOut(nil)
    }

    private func hideMainWindow() {
        guard mainWindow != nil else { return }
        if isMainWindowCurrentlyFullScreen() {
            hideMainWindowAfterExitFullScreen = true
            #if BEAVER_TESTING
            if testHooks.headless {
                testHooks.onToggleFullScreen?()
                return
            }
            #endif
            mainWindow.toggleFullScreen(nil)
            return
        }
        hideMainWindowAfterExitFullScreen = false
        orderOutMainWindow()
    }

    private func ensureMainWindowOnScreen() {
        guard mainWindow != nil else { return }
        guard !isMainWindowCurrentlyMiniaturized(), !isMainWindowCurrentlyFullScreen() else { return }
        let current = currentMainWindowFrame()
        let minSize = mainWindow.minSize
        guard let recovered = WindowGeometry.reconcileMainWindowFrame(current, minSize: minSize) else { return }
        applyMainWindowFrame(recovered, display: isMainWindowCurrentlyVisible())
    }

    private func showMainWindow() {
        guard !isSelfTest, mainWindow != nil else { return }
        if let quick = botQuickPanel, quick.isShown, !quick.isPinned {
            hideBotQuick()
        }
        hideMainWindowAfterExitFullScreen = false
        #if BEAVER_TESTING
        if testHooks.headless {
            if isMainWindowCurrentlyMiniaturized() {
                testHooks.onDeminiaturizeMainWindow?()
            }
            ensureMainWindowOnScreen()
            testHooks.onShowMainWindow?()
            activateApp()
            return
        }
        #endif
        if mainWindow.isMiniaturized {
            mainWindow.deminiaturize(nil)
        }
        ensureMainWindowOnScreen()
        mainWindow.makeKeyAndOrderFront(nil)
        activateApp()
    }

    @objc private func handleScreenChange() {
        sidePanel?.handleScreenParametersChanged()
        repositionBotQuickIfShown()
        ensureMainWindowOnScreen()
    }

    @objc private func handleActiveSpaceChange() {
        sidePanel?.handleActiveSpaceChanged()
        repositionBotQuickIfShown()
    }

    @objc private func handleAppDidResignActive() {
        scheduleBotClose()
    }

    @objc private func openMainWindowMenu() {
        showMainWindow()
    }

    @objc private func toggleTempFrontMenu() {
        guard let panel = sidePanel else { return }
        panel.toggleTemporaryFront()
        refreshStatusUI()
    }

    @objc private func toggleSidePanelMenu() {
        guard let panel = sidePanel else { return }
        if panel.isPanelVisible {
            panel.hidePanel()
        } else {
            panel.showAndScheduleFade()
        }
        refreshStatusUI()
    }

    @objc private func toggleCompactMenu() {
        guard let panel = sidePanel else { return }
        panel.setCompactMode(!panel.isCompact, animated: true)
        refreshStatusUI()
    }

    @objc private func setAlwaysOnTopMenu() {
        guard let panel = sidePanel else { return }
        panel.setAlwaysOnTop(true)
        refreshStatusUI()
    }

    @objc private func setDesktopLayerMenu() {
        guard let panel = sidePanel else { return }
        panel.setAlwaysOnTop(false)
        refreshStatusUI()
    }

    @objc private func openExpiryMenu() {
        handleNativeUIAction(.expiry)
    }

    @objc private func refreshMenu() {
        handleNativeUIAction(.refresh)
    }

    @objc private func togglePauseMenu() {
        callNativeAction(.pause)
    }

    @objc private func quitMenu() {
        requestQuit()
    }

    private func handleNativeUIAction(_ action: NativeAction) {
        switch action {
        case .home, .tasks, .setup, .lead, .work, .review, .bot, .quota, .expiry, .rules, .smart:
            showMainWindow()
            callNativeAction(action)
        case .pause, .refresh:
            callNativeAction(action)
        case .quit:
            requestQuit()
        }
    }

    // MARK: - Bot Quick Window & Bridge

    private func wireSidePanelBotCallbacks(_ panel: SidePanel) {
        panel.botQuickPinned = { [weak self] in self?.botQuickPanel?.isPinned == true }
        panel.onBotHoverChanged = { [weak self] inside in
            guard let self else { return }
            if inside {
                self.botCloseTimer?.invalidate()
                if self.botQuickPanel?.isShown != true { self.openBotQuick(pinned: false) }
            } else {
                self.scheduleBotClose()
            }
        }
        panel.onToggleBotQuick = { [weak self] in
            self?.toggleBotQuick()
        }
        panel.onDismissBotQuick = { [weak self] in
            self?.hideBotQuick()
        }
        panel.onGeometryChanged = { [weak self] in
            self?.repositionBotQuickIfShown()
        }
    }

    private func isBotQuickHeadless() -> Bool {
        #if BEAVER_TESTING
        return isSelfTest || testHooks.headless
        #else
        return isSelfTest
        #endif
    }

    private func ensureBotQuickPanel() -> BotQuickPanel {
        if let existing = botQuickPanel {
            return existing
        }
        let headless = isBotQuickHeadless()
        let quick = BotQuickPanel(resourceURL: resourceURL, headless: headless, captureTestErrors: isSelfTest)
        quick.delegate = self
        quick.onRawMessage = { [weak self] raw in
            _ = self?.handleBotQuickRawBody(raw)
        }
        quick.onShownChanged = { [weak self] shown in
            guard let self else { return }
            self.sidePanel?.setBotQuickOpen(shown)
            if let monitor = self.globalEscapeMonitor {
                NSEvent.removeMonitor(monitor)
                self.globalEscapeMonitor = nil
            }
            if shown && !headless {
                self.globalEscapeMonitor = NSEvent.addGlobalMonitorForEvents(matching: .keyDown) { [weak self] event in
                    if event.keyCode == 53 { self?.hideBotQuick() }
                }
            }
        }
        quick.containerView.onHoverChanged = { [weak self] inside in
            if inside { self?.botCloseTimer?.invalidate() } else { self?.scheduleBotClose() }
        }
        botQuickPanel = quick
        return quick
    }

    private func currentBotQuickPlacement() -> (edge: DockEdge, anchor: NSRect, rail: NSRect, railWinNum: Int, railFloating: Bool, visible: NSRect) {
        if let panel = sidePanel, panel.isPanelVisible {
            let visible = panel.effectiveVisibleFrame().visible
            let anchor = panel.botButtonAnchorRect()
            let winNum = isBotQuickHeadless() ? 0 : panel.windowNumber
            return (panel.currentEdge, anchor, panel.frame, winNum, panel.isEffectivelyFloating, visible)
        }
        let visible = WindowGeometry.initialVisibleFrame() ?? NSRect(x: 0, y: 0, width: 1280, height: 800)
        let size = SidePanel.compactVerticalSize
        let rail = NSRect(
            x: visible.maxX - 10 - size.width,
            y: visible.midY - size.height / 2,
            width: size.width,
            height: size.height
        )
        return (.right, rail, rail, 0, true, visible)
    }

    private func openBotQuick(pinned: Bool = true, room: String = "") {
        guard !isTerminating else { return }
        sidePanel?.dismissPeek()
        botCloseTimer?.invalidate()
        let quick = ensureBotQuickPanel()
        quick.requestedRoom = room
        quick.setPinned(pinned)
        let p = currentBotQuickPlacement()
        sidePanel?.setBotQuickOpen(true)
        quick.showPanel(
            edge: p.edge,
            anchorRect: p.anchor,
            railFrame: p.rail,
            railWindowNumber: p.railWinNum,
            railIsFloating: p.railFloating,
            visibleFrame: p.visible
        )
        // Always ask the owning view for the current selection on reopen.
        requestBotSyncFromMain()
    }

    private func toggleBotQuick() {
        if let quick = botQuickPanel, quick.isShown {
            if quick.isPinned {
                hideBotQuick()
            } else {
                botCloseTimer?.invalidate()
                quick.setPinned(true)
            }
        } else {
            openBotQuick()
        }
    }

    private func scheduleBotClose() {
        botCloseTimer?.invalidate()
        guard let quick = botQuickPanel, quick.isShown, !quick.isPinned else { return }
        botCloseTimer = Timer.scheduledTimer(withTimeInterval: 0.30, repeats: false) { [weak self] _ in
            guard let self, let quick = self.botQuickPanel, quick.isShown, !quick.isPinned else { return }
            let point = NSEvent.mouseLocation
            if quick.frame.contains(point) { return }
            if let rail = self.sidePanel, rail.isPanelVisible, rail.botButtonAnchorRect().contains(point) { return }
            self.hideBotQuick()
        }
    }

    private func hideBotQuick() {
        botCloseTimer?.invalidate()
        botQuickPanel?.hidePanel()
        sidePanel?.setBotQuickOpen(false)
    }

    private func repositionBotQuickIfShown() {
        guard let quick = botQuickPanel, quick.isShown else { return }
        let p = currentBotQuickPlacement()
        quick.repositionIfShown(
            edge: p.edge,
            anchorRect: p.anchor,
            railFrame: p.rail,
            railWindowNumber: p.railWinNum,
            railIsFloating: p.railFloating,
            visibleFrame: p.visible
        )
    }

    private func teardownBotQuick() {
        botQuickPanel?.teardown()
        botQuickPanel = nil
        sidePanel?.setBotQuickOpen(false)
    }

    private func requestBotSyncFromMain() {
        if let syncJSON = BotQuickMessage(action: .sync, value: nil).serializedCommandJSON() {
            sendBotCommandToMain(json: syncJSON, isSync: true)
        }
    }

    @discardableResult
    private func handleBotQuickRawBody(_ rawBody: Any) -> Bool {
        guard let msg = BotQuickMessage.parse(body: rawBody) else {
            return false
        }
        handleBotQuickMessage(msg)
        return true
    }

    private func handleBotQuickMessage(_ msg: BotQuickMessage) {
        switch msg.action {
        case .sync:
            if let json = msg.serializedCommandJSON() {
                sendBotCommandToMain(json: json, isSync: true)
            }
        case .chat, .toggle, .mode, .target, .effort, .person:
            if let json = msg.serializedCommandJSON() {
                sendBotCommandToMain(json: json)
            }
        case .save, .off:
            if let json = msg.serializedCommandJSON() {
                sendBotCommandToMain(json: json)
            }
        case .panel:
            hideBotQuick()
            handleNativeUIAction(.bot)
        case .close:
            hideBotQuick()
        case .pin:
            botQuickPanel?.setPinned(msg.value == "1")
            scheduleBotClose()
        case .resize:
            guard let quick = botQuickPanel, let value = msg.value, let height = Int(value),
                  quick.requestedHeight != CGFloat(height) else { return }
            quick.requestedHeight = CGFloat(height)
            repositionBotQuickIfShown()
        }
    }

    private func sendBotCommandToMain(json: String, isSync: Bool = false) {
        let invoke = { [weak self] in
            guard let self = self else { return }
            if !self.isWebReady {
                if isSync {
                    self.pendingBotCommandJSONs.removeAll(where: { $0 == json })
                }
                if self.pendingBotCommandJSONs.count < 32 {
                    self.pendingBotCommandJSONs.append(json)
                }
                return
            }
            self.dispatchBotCommandJSON(json, retryOnMissingFn: isSync ? 1 : 0)
        }
        if Thread.isMainThread {
            invoke()
        } else {
            DispatchQueue.main.async(execute: invoke)
        }
    }

    private func flushPendingBotCommands() {
        guard isWebReady else { return }
        if botQuickPanel?.isShown == true && pendingBotCommandJSONs.isEmpty {
            requestBotSyncFromMain()
            return
        }
        let queued = pendingBotCommandJSONs
        pendingBotCommandJSONs.removeAll()
        let syncJSON = BotQuickMessage(action: .sync, value: nil).serializedCommandJSON()
        for item in queued {
            dispatchBotCommandJSON(item, retryOnMissingFn: item == syncJSON ? 1 : 0)
        }
    }

    private func dispatchBotCommandJSON(_ json: String, retryOnMissingFn: Int) {
        #if BEAVER_TESTING
        if let hook = testHooks.onBotCommandJSON {
            hook(json)
            if testHooks.headless { return }
        } else if testHooks.headless {
            return
        }
        #endif
        guard let wv = webView else { return }
        wv.callAsyncJavaScript(
            "if (typeof window.botCommand === 'function') { window.botCommand(JSON.parse(json)); return true; } return false;",
            arguments: ["json": json],
            in: nil,
            in: .page
        ) { [weak self] result in
            guard retryOnMissingFn > 0 else { return }
            let handled: Bool
            if case .success(let val) = result {
                handled = extractBool(val) == true
            } else {
                handled = false
            }
            if !handled {
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) { [weak self] in
                    guard let self = self, self.isWebReady, !self.isTerminating else { return }
                    self.dispatchBotCommandJSON(json, retryOnMissingFn: retryOnMissingFn - 1)
                }
            }
        }
    }

    #if BEAVER_TESTING
    var botQuickForTest: BotQuickPanel? { botQuickPanel }
    func triggerOpenBotQuickForTest() { openBotQuick(pinned: false) }
    func triggerToggleBotQuickForTest() { toggleBotQuick() }
    @discardableResult
    func triggerBotQuickMessageForTest(_ rawBody: Any) -> Bool { handleBotQuickRawBody(rawBody) }
    #endif

    private func requestQuit() {
        if allowImmediateTerminate || isSelfTest {
            terminateNow()
            return
        }
        if isPauseExiting || isDispatchingWebQuit {
            return
        }
        sidePanel?.dismissPeek()
        hideBotQuick()
        if webLoadFailed || !isWebReady || webQuitLocked {
            pauseAndTerminate()
            return
        }
        showMainWindow()
        isDispatchingWebQuit = true
        let quitTimeout: TimeInterval
        #if BEAVER_TESTING
        quitTimeout = testHooks.webQuitTimeout
        #else
        quitTimeout = 2.0
        #endif
        callNativeAction(.quit, timeout: quitTimeout) { [weak self] handled in
            guard let self = self else { return }
            self.isDispatchingWebQuit = false
            if !handled && !self.allowImmediateTerminate && !self.isPauseExiting {
                self.pauseAndTerminate()
            }
        }
    }

    private func currentUptime() -> TimeInterval {
        #if BEAVER_TESTING
        if let now = testHooks.nowUptime {
            return now()
        }
        #endif
        return ProcessInfo.processInfo.systemUptime
    }

    private func isPauseConfirmedOnExit() -> Bool {
        let now = currentUptime()
        processLock.lock()
        let ts = lastQuitPauseUptime
        processLock.unlock()
        return ts > 0 && now >= ts && (now - ts) < 10.0
    }

    private func markQuitPauseConfirmed(_ confirmed: Bool) {
        let now = confirmed ? currentUptime() : 0
        processLock.lock()
        lastQuitPauseUptime = now
        processLock.unlock()
    }

    private func isQuitPending() -> Bool {
        processLock.lock()
        let pending = quitPending
        processLock.unlock()
        return pending
    }

    private func clearQuitPending(generation: UInt64) {
        processLock.lock()
        if quitGeneration == generation {
            quitPending = false
            quitBlockStarted = false
        }
        processLock.unlock()
    }

    private func sendQuitPauseToPython(timeout: TimeInterval) -> Bool {
        guard let data = try? JSONSerialization.data(withJSONObject: ["id": NSNumber(value: Int64(900_000_099)), "op": "quit"]) else {
            markQuitPauseConfirmed(false)
            return false
        }
        let reply = runPythonBridge(requestId: 900_000_099, op: "quit", rawJSONData: data, timeout: timeout)
        if extractBool(reply["ok"]) == true,
           let payload = reply["data"] as? [String: Any],
           extractBool(payload["paused"]) == true {
            markQuitPauseConfirmed(true)
            DispatchQueue.main.async { [weak self] in
                guard let self = self else { return }
                self.isPaused = true
                self.snapshot.applyPythonData(payload)
                self.refreshStatusUI()
            }
            return true
        }
        markQuitPauseConfirmed(false)
        return false
    }

    private func pauseAndTerminate(confirmed: Bool = false) {
        let begin = { [weak self] in
            guard let self = self, !self.isSelfTest else { return }
            if self.isPauseExiting || self.allowImmediateTerminate { return }
            self.isPauseExiting = true
            self.sidePanel?.dismissPeek()
            self.hideBotQuick()
            DispatchQueue.main.async { [weak self] in
                guard let self = self, !self.isSelfTest else { return }
                if self.allowImmediateTerminate { return }
                if self.isPauseConfirmedOnExit() {
                    self.terminateNow()
                    return
                }
                if !confirmed {
                    self.activateApp()
                    guard self.presentQuitConfirmAlert() else {
                        self.isPauseExiting = false
                        return
                    }
                }
                self.processLock.lock()
                self.quitGeneration &+= 1
                let gen = self.quitGeneration
                self.quitPending = true
                self.quitBlockStarted = false
                self.processLock.unlock()

                let hungDelay: TimeInterval
                let pauseTimeout: TimeInterval
                #if BEAVER_TESTING
                hungDelay = self.testHooks.hungCancelDelay
                pauseTimeout = self.testHooks.quitPauseTimeout
                #else
                hungDelay = 1.5
                pauseTimeout = 5.0
                #endif

                let cancelHung = DispatchWorkItem { [weak self] in
                    guard let self = self else { return }
                    self.processLock.lock()
                    let procToKill = (self.quitGeneration == gen && !self.quitBlockStarted) ? self.activeProcess : nil
                    self.processLock.unlock()
                    if let proc = procToKill {
                        self.terminateProcess(proc)
                    }
                }
                DispatchQueue.global(qos: .userInitiated).asyncAfter(deadline: .now() + hungDelay, execute: cancelHung)
                self.bridgeQueue.async { [weak self] in
                    guard let self = self else { return }
                    self.processLock.lock()
                    if self.quitGeneration == gen {
                        self.quitBlockStarted = true
                    }
                    self.processLock.unlock()
                    cancelHung.cancel()
                    if !self.isPauseConfirmedOnExit() {
                        _ = self.sendQuitPauseToPython(timeout: pauseTimeout)
                    }
                    let confirmedNow = self.isPauseConfirmedOnExit()
                    self.clearQuitPending(generation: gen)
                    DispatchQueue.main.async {
                        if confirmedNow && self.isPauseConfirmedOnExit() {
                            self.terminateNow()
                            return
                        }
                        defer { self.isPauseExiting = false }
                        self.activateApp()
                        self.presentQuitFailureAlert()
                    }
                }
            }
        }
        if Thread.isMainThread {
            begin()
        } else {
            DispatchQueue.main.async(execute: begin)
        }
    }

    private func terminateNow() {
        let perform = {
            if self.allowImmediateTerminate { return }
            self.allowImmediateTerminate = true
            self.terminateActiveProcess()
            #if BEAVER_TESTING
            if let hook = self.testHooks.onTerminateNow {
                hook()
                return
            }
            if self.testHooks.headless {
                return
            }
            #endif
            DispatchQueue.main.async {
                NSApp.terminate(nil)
            }
        }
        if Thread.isMainThread {
            perform()
        } else {
            DispatchQueue.main.async(execute: perform)
        }
    }

    private func callNativeAction(_ action: NativeAction, timeout: TimeInterval? = nil, completion: ((Bool) -> Void)? = nil) {
        let invoke = {
            if !self.isWebReady && action != .quit && !self.isSelfTest {
                self.pendingAction = action
                completion?(true)
                return
            }
            var finished = false
            var timeoutWork: DispatchWorkItem?
            let finish: (Bool) -> Void = { handled in
                let deliver = {
                    guard !finished else { return }
                    finished = true
                    timeoutWork?.cancel()
                    timeoutWork = nil
                    completion?(handled)
                }
                if Thread.isMainThread {
                    deliver()
                } else {
                    DispatchQueue.main.async(execute: deliver)
                }
            }
            if let timeout = timeout, timeout > 0 {
                let work = DispatchWorkItem { finish(false) }
                timeoutWork = work
                DispatchQueue.main.asyncAfter(deadline: .now() + timeout, execute: work)
            }
            #if BEAVER_TESTING
            if action == .quit, let hook = self.testHooks.callWebQuit {
                hook(finish)
                return
            }
            if self.testHooks.headless {
                finish(false)
                return
            }
            #endif
            guard let wv = self.webView else {
                finish(false)
                return
            }
            wv.callAsyncJavaScript(
                "if (typeof window.nativeAction === 'function') { window.nativeAction(action); return true; } return false;",
                arguments: ["action": action.rawValue],
                in: nil,
                in: .page
            ) { result in
                switch result {
                case .success(let value):
                    finish(extractBool(value) == true)
                case .failure:
                    finish(false)
                }
            }
        }
        if Thread.isMainThread {
            invoke()
        } else {
            DispatchQueue.main.async(execute: invoke)
        }
    }

    // MARK: - WKScriptMessageHandler

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.name == "beaver",
              message.webView === webView,
              message.frameInfo.isMainFrame,
              let raw = message.body as? String,
              let rawData = raw.data(using: .utf8),
              let payload = (try? JSONSerialization.jsonObject(with: rawData, options: [])) as? [String: Any] else {
            return
        }

        if let op = payload["op"] as? String, op == "native" {
            handleNativeMessage(payload)
            return
        }

        guard let requestId = extractInt64(payload["id"]) else {
            return
        }
        guard let op = payload["op"] as? String, !op.isEmpty else {
            sendReply(makeErrorReply(id: requestId, error: "invalid op"))
            return
        }

        // Installation checks only load the real home page, never run the
        // mutating smoke suite or launch background Bot operations on this store.
        if checkStartup && op != "state" { return }
        enqueueBridgeRequest(requestId: requestId, op: op, rawData: rawData)
    }

    private func enqueueBridgeRequest(requestId: Int64, op: String, rawData: Data) {
        let timeout: TimeInterval
        if op == "quit" || op == "pause" {
            #if BEAVER_TESTING
            timeout = testHooks.bridgeQuitTimeout
            #else
            timeout = 25.0
            #endif
        } else {
            timeout = 120.0
        }
        bridgeQueue.async { [weak self] in
            guard let self = self else { return }
            if self.isQuitPending() {
                if op == "quit" { self.markQuitPauseConfirmed(false) }
                self.sendReply(self.makeErrorReply(id: requestId, error: "正在退出，已取消当前请求"))
                return
            }
            let reply = self.runPythonBridge(requestId: requestId, op: op, rawJSONData: rawData, timeout: timeout)
            if self.checkStartup, extractBool(reply["ok"]) != true {
                let message = (reply["error"] as? String) ?? "读取工坊数据失败"
                DispatchQueue.main.async { self.finishSelfTest(success: false, message: message) }
                return
            }
            if self.checkStartup, let data = reply["data"] as? [String: Any],
               let tools = data["available"] as? [String] {
                DispatchQueue.main.async { self.startupTools = tools }
            }
            self.sendReply(reply)
        }
    }

    private func handleNativeMessage(_ payload: [String: Any]) {
        guard let action = payload["action"] as? String else { return }
        switch action {
        case "frame-layout":
            guard let win=mainWindow as? BeaverPanelWindow, let height=payload["height"] as? NSNumber,let rows=payload["rects"] as? [[Double]] else{return}
            win.headerHeight=min(110,CGFloat(height.doubleValue))
            win.buttons=rows.prefix(64).compactMap { r in r.count==4 ? NSRect(x:r[0],y:r[1],width:r[2]-r[0],height:r[3]-r[1]):nil }
        case "hide":
            if !isSelfTest {
                hideMainWindow()
            }
        case "quit":
            if !isSelfTest {
                if isWebReady {
                    webQuitLocked = true
                }
                pauseAndTerminate()
            }
        case "ready":
            webLoadFailed = false
            webQuitLocked = false
            if let paused = extractBool(payload["paused"]) {
                isPaused = paused
                if !paused { markQuitPauseConfirmed(false) }
            }
            if let count = extractInt64(payload["count"]) {
                let pending = max(0, Int(clamping: count))
                pendingTaskCount = pending
                snapshot.pendingCount = pending
            }
            if let running = extractInt64(payload["running"]) {
                let run = max(0, Int(clamping: running))
                runningTaskCount = run
                snapshot.runningCount = run
            }
            snapshot.loaded = true
            isWebReady = true
            flushPendingBotCommands()
            if !isSelfTest {
                refreshStatusUI()
                if let pending = pendingAction {
                    pendingAction = nil
                    callNativeAction(pending)
                }
            } else if checkStartup {
                let names = startupTools.isEmpty ? "未找到" : startupTools.joined(separator: "、")
                finishSelfTest(success: true, message: "首页已读取 · " + dataDirURL.path + " · 本机入口：" + names + "（登录和调用未验证）")
            } else {
                startSelfTestChecksIfNeeded()
            }
        case "botState":
            guard let stateJSON = serializeBotStateJSON(payload["state"]) else { return }
            lastBotStateJSON = stateJSON
            if let state = payload["state"] as? [String: Any], let enabled = extractBool(state["enabled"]) {
                sidePanel?.showBotMode(enabled)
            }
            #if BEAVER_TESTING
            testHooks.onBotSyncJSON?(stateJSON)
            #endif
            botQuickPanel?.deliverBotState(json: stateJSON)
        case "botQuick":
            openBotQuick(room: payload["room"] as? String ?? "")
        case "status":
            if let paused = extractBool(payload["paused"]) {
                isPaused = paused
                if !paused { markQuitPauseConfirmed(false) }
            }
            if let count = extractInt64(payload["count"]) {
                let pending = max(0, Int(clamping: count))
                pendingTaskCount = pending
                snapshot.pendingCount = pending
            }
            if let running = extractInt64(payload["running"]) {
                let run = max(0, Int(clamping: running))
                runningTaskCount = run
                snapshot.runningCount = run
            }
            snapshot.loaded = true
            if !isSelfTest {
                refreshStatusUI()
            }
        default:
            break
        }
    }

    // MARK: - Python Subprocess Bridge

    private func setActiveProcess(_ process: Process?) {
        processLock.lock()
        activeProcess = process
        processLock.unlock()
    }

    private func clearActiveProcessIfMatching(_ target: Process) {
        processLock.lock()
        if activeProcess === target {
            activeProcess = nil
        }
        processLock.unlock()
    }

    private func terminateProcess(_ proc: Process) {
        guard proc.isRunning else { return }
        let pid = proc.processIdentifier
        proc.terminate()
        usleep(50_000)
        if proc.isRunning && pid > 0 {
            kill(pid, SIGKILL)
        }
    }

    private func terminateProcessIfMatching(_ target: Process) {
        processLock.lock()
        let proc = activeProcess
        processLock.unlock()
        guard proc === target else { return }
        terminateProcess(target)
    }

    private func terminateActiveProcess() {
        processLock.lock()
        let proc = activeProcess
        processLock.unlock()
        guard let proc = proc else { return }
        terminateProcess(proc)
    }

    private func makeErrorReply(id: Int64, error: String) -> [String: Any] {
        [
            "id": NSNumber(value: id),
            "ok": NSNumber(value: false),
            "data": NSNull(),
            "error": error,
        ]
    }

    private func observePythonReply(op: String, parsed: [String: Any]) {
        guard extractBool(parsed["ok"]) == true, let data = parsed["data"] as? [String: Any] else {
            return
        }
        if let paused = extractBool(data["paused"]) {
            if op == "quit" && paused {
                markQuitPauseConfirmed(true)
            } else if !paused {
                markQuitPauseConfirmed(false)
            }
        }
        DispatchQueue.main.async { [weak self] in
            guard let self = self else { return }
            self.snapshot.applyPythonData(data)
            self.isPaused = self.snapshot.paused
            if let r = self.snapshot.runningCount { self.runningTaskCount = r }
            if let p = self.snapshot.pendingCount { self.pendingTaskCount = p }
            if !self.isSelfTest {
                self.refreshStatusUI()
            }
        }
    }

    private func failPythonBridge(requestId: Int64, op: String, error: String) -> [String: Any] {
        if op == "quit" {
            markQuitPauseConfirmed(false)
        }
        return makeErrorReply(id: requestId, error: error)
    }

    private func finalizeParsedPythonReply(requestId: Int64, op: String, rawParsed: [String: Any]) -> [String: Any] {
        var parsed = rawParsed
        guard let ok = extractBool(parsed["ok"]) else {
            return failPythonBridge(requestId: requestId, op: op, error: "invalid response flag from backend")
        }
        guard extractInt64(parsed["id"]) == requestId else {
            return failPythonBridge(requestId: requestId, op: op, error: "本地回执编号不匹配")
        }
        if op == "quit" {
            if ok {
                let confirmedPaused = (parsed["data"] as? [String: Any]).flatMap { extractBool($0["paused"]) } == true
                if !confirmedPaused {
                    return failPythonBridge(requestId: requestId, op: op, error: "未能确认新单已暂停，工坊仍在运行")
                }
            } else {
                markQuitPauseConfirmed(false)
            }
        }
        if parsed["data"] == nil { parsed["data"] = NSNull() }
        if parsed["error"] == nil { parsed["error"] = NSNull() }
        observePythonReply(op: op, parsed: parsed)
        return parsed
    }

    private func runPythonBridge(requestId: Int64, op: String, rawJSONData: Data, timeout: TimeInterval = 120.0) -> [String: Any] {
        #if BEAVER_TESTING
        if let runner = testHooks.pythonRunner {
            let reply = runner(requestId, op, rawJSONData, timeout)
            return finalizeParsedPythonReply(requestId: requestId, op: op, rawParsed: reply)
        }
        #endif
        guard let resURL = resourceURL else {
            return failPythonBridge(requestId: requestId, op: op, error: "missing resource directory")
        }
        let pythonURL = resURL.appendingPathComponent("runtime/bin/python3.12").standardizedFileURL
        let scriptURL = resURL.appendingPathComponent("core/panel.py").standardizedFileURL
        let fm = FileManager.default
        guard fm.isExecutableFile(atPath: pythonURL.path) else {
            return failPythonBridge(requestId: requestId, op: op, error: "python runtime not executable: \(pythonURL.path)")
        }
        guard fm.fileExists(atPath: scriptURL.path) else {
            return failPythonBridge(requestId: requestId, op: op, error: "panel.py not found: \(scriptURL.path)")
        }

        let proc = Process()
        proc.executableURL = pythonURL
        proc.arguments = ["-I", "-B", scriptURL.path]
        proc.currentDirectoryURL = resURL
        #if BEAVER_TESTING
        if let envOverride = testHooks.pythonEnvOverride {
            proc.environment = envOverride
        } else {
            proc.environment = [
                "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
                "LANG": "en_US.UTF-8",
                "LC_ALL": "en_US.UTF-8",
                "HOME": dataDirURL.appendingPathComponent("profile").path,
                "TMPDIR": dataDirURL.path,
                "BEAVER_DATA": dataDirURL.path,
                "BEAVER_OC_CONFIG": dataDirURL.appendingPathComponent("profile/oc").path, "BEAVER_V3": "1",
            ]
        }
        #else
        proc.environment = [
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "LANG": "en_US.UTF-8",
            "LC_ALL": "en_US.UTF-8",
            "HOME": dataDirURL.appendingPathComponent("profile").path,
            "TMPDIR": dataDirURL.path,
            "BEAVER_DATA": dataDirURL.path,
            "BEAVER_OC_CONFIG": dataDirURL.appendingPathComponent("profile/oc").path, "BEAVER_V3": "1",
        ]
        #endif

        let stdinPipe = Pipe()
        let stdoutPipe = Pipe()
        let stderrPipe = Pipe()
        proc.standardInput = stdinPipe
        proc.standardOutput = stdoutPipe
        proc.standardError = stderrPipe

        setActiveProcess(proc)
        defer { clearActiveProcessIfMatching(proc) }

        do {
            try proc.run()
        } catch {
            try? stdinPipe.fileHandleForWriting.close()
            try? stdoutPipe.fileHandleForReading.close()
            try? stderrPipe.fileHandleForReading.close()
            return failPythonBridge(requestId: requestId, op: op, error: "failed to launch python: \(error.localizedDescription)")
        }

        let ioLock = NSLock()
        var stdoutData = Data()
        var stderrData = Data()
        let group = DispatchGroup()

        group.enter()
        ioQueue.async {
            let data = (try? stdoutPipe.fileHandleForReading.readToEnd()) ?? Data()
            try? stdoutPipe.fileHandleForReading.close()
            ioLock.lock()
            stdoutData = data
            ioLock.unlock()
            group.leave()
        }

        group.enter()
        ioQueue.async {
            let data = (try? stderrPipe.fileHandleForReading.readToEnd()) ?? Data()
            try? stderrPipe.fileHandleForReading.close()
            ioLock.lock()
            stderrData = data
            ioLock.unlock()
            group.leave()
        }

        group.enter()
        ioQueue.async {
            if !rawJSONData.isEmpty {
                try? stdinPipe.fileHandleForWriting.write(contentsOf: rawJSONData)
            }
            try? stdinPipe.fileHandleForWriting.close()
            group.leave()
        }

        let timedOutLock = NSLock()
        var didTimeout = false
        let timeoutWork = DispatchWorkItem { [weak self] in
            timedOutLock.lock()
            didTimeout = true
            timedOutLock.unlock()
            self?.terminateProcessIfMatching(proc)
        }
        ioQueue.asyncAfter(deadline: .now() + timeout, execute: timeoutWork)
        proc.waitUntilExit()
        timeoutWork.cancel()
        let ioResult = group.wait(timeout: .now() + 1.0)

        timedOutLock.lock()
        let timedOut = didTimeout
        timedOutLock.unlock()
        if timedOut {
            return failPythonBridge(requestId: requestId, op: op, error: "backend timed out after \(Int(timeout))s")
        }
        if ioResult == .timedOut {
            return failPythonBridge(requestId: requestId, op: op, error: "backend output did not finish")
        }

        ioLock.lock()
        let finalStdout = stdoutData
        let finalStderr = stderrData
        ioLock.unlock()

        let stderrText = (String(data: finalStderr, encoding: .utf8) ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let status = proc.terminationStatus
        let cleanExit = (proc.terminationReason == .exit && status == 0)

        if !finalStdout.isEmpty,
           let stdoutText = String(data: finalStdout, encoding: .utf8),
           let utf8Data = stdoutText.data(using: .utf8),
           let parsed = (try? JSONSerialization.jsonObject(with: utf8Data, options: [])) as? [String: Any],
           let ok = extractBool(parsed["ok"]) {
            if cleanExit || !ok {
                return finalizeParsedPythonReply(requestId: requestId, op: op, rawParsed: parsed)
            }
        }

        if status != 0 {
            let suffix = stderrText.isEmpty ? "" : ": \(stderrText.prefix(500))"
            return failPythonBridge(requestId: requestId, op: op, error: "backend exited with status \(status)\(suffix)")
        }
        if finalStdout.isEmpty {
            let suffix = stderrText.isEmpty ? "" : ": \(stderrText.prefix(500))"
            return failPythonBridge(requestId: requestId, op: op, error: "empty stdout from backend\(suffix)")
        }
        return failPythonBridge(requestId: requestId, op: op, error: "invalid utf-8 json response from backend")
    }

    private func sendReply(_ reply: [String: Any]) {
        DispatchQueue.main.async { [weak self] in
            #if BEAVER_TESTING
            if let hook = self?.testHooks.onSendReply {
                hook(reply)
                return
            }
            if self?.testHooks.headless == true {
                return
            }
            #endif
            guard let wv = self?.webView else { return }
            wv.callAsyncJavaScript(
                "if (typeof window.beaverReply === 'function') { window.beaverReply(obj); }",
                arguments: ["obj": reply],
                in: nil,
                in: .page,
                completionHandler: nil
            )
        }
    }

    // MARK: - Self-Test

    private func startSelfTestTimeout() {
        selfTestTimer = Timer.scheduledTimer(withTimeInterval: 108.0, repeats: false) { [weak self] _ in
            guard let self = self else { return }
            self.finishSelfTest(success: false, message: "timeout after 108s (stage: \(self.selfTestStage))")
        }
    }

    private func startSelfTestChecksIfNeeded() {
        guard isSelfTest, !selfTestStarted, !selfTestFinished else { return }
        selfTestStarted = true
        selfTestStage = "bridge state/jobs request"

        let bridgeScript = """
        const call = (reqId, op) => new Promise((resolve, reject) => {
            if (!window.webkit || !window.webkit.messageHandlers || !window.webkit.messageHandlers.beaver) {
                reject(new Error('messageHandlers.beaver is unavailable'));
                return;
            }
            const prev = window.beaverReply;
            const prevIsFn = typeof prev === 'function';
            const cleanup = () => { if (window.beaverReply === wrapped) window.beaverReply = prev; };
            const wrapped = (obj) => {
                if (obj && obj.id === reqId) { cleanup(); resolve(obj); return; }
                if (prevIsFn) return prev.call(window, obj);
            };
            try {
                window.beaverReply = wrapped;
                window.webkit.messageHandlers.beaver.postMessage(JSON.stringify({ id: reqId, op }));
            } catch (err) {
                cleanup();
                reject(err);
            }
        });
        const stateReply = await call(900000001, 'state');
        const jobsReply = await call(900000002, 'jobs');
        return { state: stateReply, jobs: jobsReply };
        """

        webView.callAsyncJavaScript(bridgeScript, arguments: [:], in: nil, in: .page) { [weak self] result in
            guard let self = self, !self.selfTestFinished else { return }
            switch result {
            case .failure(let error):
                self.finishSelfTest(success: false, message: "bridge call failed: \(formatJSError(error))")
            case .success(let value):
                guard let pair = value as? [String: Any],
                      let stateReply = pair["state"] as? [String: Any],
                      let jobsReply = pair["jobs"] as? [String: Any] else {
                    self.finishSelfTest(success: false, message: "bridge reply is not an object")
                    return
                }
                guard extractInt64(stateReply["id"]) == 900_000_001, extractBool(stateReply["ok"]) == true,
                      let stateData = stateReply["data"] as? [String: Any],
                      let initialPaused = extractBool(stateData["paused"]),
                      extractInt64(stateData["rev"]) != nil,
                      let groups = stateData["groups"] as? [Any],
                      let stateJobs = stateData["jobs"] as? [Any] else {
                    let detail = (stateReply["error"] as? String) ?? "invalid state reply"
                    self.finishSelfTest(success: false, message: "state bridge failed: \(detail)")
                    return
                }
                guard extractInt64(jobsReply["id"]) == 900_000_002, extractBool(jobsReply["ok"]) == true,
                      let jobsData = jobsReply["data"] as? [String: Any],
                      let jobsList = jobsData["jobs"] as? [Any] else {
                    let detail = (jobsReply["error"] as? String) ?? "invalid jobs reply"
                    self.finishSelfTest(success: false, message: "jobs bridge failed: \(detail)")
                    return
                }
                let availableCount = (stateData["available"] as? [Any])?.count ?? 0
                let pyInfo = "tools=\(availableCount),groups=\(groups.count),jobs=\(stateJobs.count)/\(jobsList.count)"
                self.runFivePagesSelfTest(initialPaused: initialPaused, pyInfo: pyInfo)
            }
        }
    }

    private func runFivePagesSelfTest(initialPaused: Bool, pyInfo: String) {
        guard !selfTestFinished else { return }
        selfTestStage = "reading 5 pages"
        let pagesScript = """
        const sleep = (ms) => new Promise(r => setTimeout(r, ms));
        const getTabs = () => Array.from(document.querySelectorAll('nav.tabs button, header .tabs button, [role="tablist"] [role="tab"]'));
        const cleanLabel = (el) => {
            const clone = el.cloneNode(true);
            clone.querySelectorAll('.counter, .badge, .pill').forEach(n => n.remove());
            return (clone.textContent || '').replace(/\\s+/g, ' ').trim();
        };
        let tabs = getTabs();
        for (let t = 0; t < 15 && tabs.length < 5; t++) {
            await sleep(100);
            tabs = getTabs();
        }
        if (tabs.length < 5) {
            return { ok: false, error: 'expected >=5 tabs, got ' + tabs.length };
        }
        const pages = [];
        const sigs = new Set();
        for (let i = 0; i < 5; i++) {
            const cur = getTabs();
            const btn = cur[i];
            if (!btn) return { ok: false, error: 'missing tab ' + i };
            btn.click();
            await sleep(35);
            const after = getTabs();
            const main = document.querySelector('main') || document.querySelector('#app');
            const rawText = ((main && (main.innerText || main.textContent)) || '').replace(/\\s+/g, ' ').trim();
            const headEl = main && main.querySelector('h1, h2');
            const heading = ((headEl && (headEl.innerText || headEl.textContent)) || '').replace(/\\s+/g, ' ').trim();
            const active = !!(after[i] && (after[i].classList.contains('active') || after[i].getAttribute('aria-selected') === 'true'));
            const label = cleanLabel(after[i] || btn) || ('page' + i);
            if (!rawText.length) {
                return { ok: false, error: 'empty page ' + i + ' (' + label + ')' };
            }
            sigs.add(rawText.slice(0, 160) + '#' + rawText.length);
            pages.push({ index: i, label, heading, active, len: rawText.length });
        }
        let nativeActionOk = false;
        let quitDialogOk = false;
        if (typeof window.nativeAction === 'function') {
            window.nativeAction('tasks');
            await sleep(35);
            const afterTasks = getTabs();
            const onTasks = !!(afterTasks[3] && (afterTasks[3].classList.contains('active') || afterTasks[3].getAttribute('aria-selected') === 'true'));
            window.nativeAction('home');
            await sleep(35);
            const afterHome = getTabs();
            const onHome = !!(afterHome[0] && (afterHome[0].classList.contains('active') || afterHome[0].getAttribute('aria-selected') === 'true'));
            nativeActionOk = onTasks && onHome;
            window.nativeAction('quit');
            await sleep(35);
            const dlg = document.querySelector('dialog[open]');
            quitDialogOk = !!dlg;
            if (dlg) {
                if (typeof window.closePop === 'function') window.closePop();
                else dlg.close();
                await sleep(20);
            }
        }
        const errs = Array.isArray(window.__beaverTestErrors) ? window.__beaverTestErrors.slice(0, 5) : [];
        return {
            ok: sigs.size >= 4 && nativeActionOk && errs.length === 0,
            pages,
            distinct: sigs.size,
            nativeActionOk,
            quitDialogOk,
            errors: errs
        };
        """
        webView.callAsyncJavaScript(pagesScript, arguments: [:], in: nil, in: .page) { [weak self] result in
            guard let self = self, !self.selfTestFinished else { return }
            switch result {
            case .failure(let error):
                self.finishSelfTest(success: false, message: "5-page readback failed: \(formatJSError(error))")
            case .success(let value):
                guard let dict = value as? [String: Any] else {
                    self.finishSelfTest(success: false, message: "5-page result invalid")
                    return
                }
                guard extractBool(dict["ok"]) == true,
                      let pages = dict["pages"] as? [[String: Any]] else {
                    let err = (dict["error"] as? String) ?? String(describing: dict["errors"] ?? dict)
                    self.finishSelfTest(success: false, message: "5-page check failed: \(err)")
                    return
                }
                let labels = pages.compactMap { $0["label"] as? String }.joined(separator: "|")
                let distinct = extractInt64(dict["distinct"]) ?? 0
                let quitDialog = extractBool(dict["quitDialogOk"]) == true
                let pageInfo = "\(pages.count)/5[\(labels)](distinct=\(distinct),nativeAction=true,quitDialog=\(quitDialog))"
                if self.isolatedTest && CommandLine.arguments.contains("--capture-pages") {
                    self.captureTestPage(0) {
                        self.runOptionalPageHook(initialPaused: initialPaused, pyInfo: pyInfo, pageInfo: pageInfo)
                    }
                } else {
                    self.runOptionalPageHook(initialPaused: initialPaused, pyInfo: pyInfo, pageInfo: pageInfo)
                }
            }
        }
    }

    private func captureTestPage(_ index: Int, done: @escaping () -> Void) {
        guard isolatedTest, index < 3 else { done(); return }
        let script = """
        document.querySelectorAll('nav.tabs button, header .tabs button, [role="tablist"] [role="tab"]')[\(index)].click();
        await new Promise(r => setTimeout(r, 180));
        return true;
        """
        webView.callAsyncJavaScript(script, arguments: [:], in: nil, in: .page) { [weak self] _ in
            guard let self = self else { return }
            self.webView.takeSnapshot(with: nil) { image, _ in
                guard let tiff = image?.tiffRepresentation, let bitmap = NSBitmapImageRep(data: tiff),
                      let png = bitmap.representation(using: .png, properties: [:]) else {
                    self.finishSelfTest(success: false, message: "page capture failed")
                    return
                }
                do {
                    try png.write(to: self.dataDirURL.appendingPathComponent("page-\(index).png"), options: .withoutOverwriting)
                    self.captureTestPage(index+1, done: done)
                } catch {
                    self.finishSelfTest(success: false, message: "cannot save isolated page capture")
                }
            }
        }
    }

    private func runOptionalPageHook(initialPaused: Bool, pyInfo: String, pageInfo: String) {
        guard !selfTestFinished else { return }
        selfTestStage = "running page hook"
        let hookScript = """
        const run = async (name, fn) => {
            const out = await fn();
            if (out === false || (out && typeof out === 'object' && out.ok === false)) {
                throw new Error(name + ' returned failure: ' + JSON.stringify(out));
            }
            return { name, kind: typeof out, ok: true };
        };
        if (full) {
            await ready;
            go(0);
            const buttons = label => Array.from(document.querySelectorAll('button')).find(b=>b.textContent.trim()===label);
            const before=await rpc('state');
            if(before.paused)load(await rpc('pause',{paused:false}));
            buttons('原聊天离线实操').click();
            if(!buttons('开始离线实操'))throw Error('没有实操确认');
            buttons('开始离线实操').click();
            for(let i=0;i<800 && busy;i++)await new Promise(r=>setTimeout(r,100));
            if(!buttons('看任务记录') || !$('pop').textContent.includes('帮手 1 次'))throw Error('实操未交付 '+$('pop').textContent.slice(0,150));
            buttons('看任务记录').click();
            const data=await rpc('state');
            const first=data.jobs[0];
            if(s.page!==3 || data.jobs.length!==before.jobs.length+1 || !first.steps.every(x=>x.state==='ok') || first.answer || first.evidence)throw Error('面板五步或脱敏失败');
            if(!document.querySelector('main').textContent.includes('原窗显示'))throw Error('任务页面未回显');
            return {name:'原生点击→双模拟→任务五步 '+first.id,kind:'object',ok:true};
        }
        if (typeof window.__beaverSelfTest === 'function') {
            return await run('__beaverSelfTest', window.__beaverSelfTest);
        }
        if (typeof window.nativeSmoke === 'function') {
            return await run('nativeSmoke', window.nativeSmoke);
        }
        return { name: 'none', kind: 'none', ok: true };
        """
        webView.callAsyncJavaScript(hookScript, arguments: ["full": CommandLine.arguments.contains("--duo-test")], in: nil, in: .page) { [weak self] result in
            guard let self = self, !self.selfTestFinished else { return }
            switch result {
            case .failure(let error):
                self.finishSelfTest(success: false, message: "page hook failed: \(formatJSError(error))")
            case .success(let value):
                let hookName = ((value as? [String: Any])?["name"] as? String) ?? "unknown"
                self.runQuitPausePersistenceSelfTest(initialPaused: initialPaused, pyInfo: pyInfo, pageInfo: pageInfo, hookName: hookName)
            }
        }
    }

    private func runPythonJSONSync(id: Int64, body: [String: Any], timeout: TimeInterval = 15.0) -> [String: Any] {
        guard let op = body["op"] as? String,
              let data = try? JSONSerialization.data(withJSONObject: body) else {
            return makeErrorReply(id: id, error: "invalid self-test payload")
        }
        return runPythonBridge(requestId: id, op: op, rawJSONData: data, timeout: timeout)
    }

    private func runQuitPausePersistenceSelfTest(initialPaused: Bool, pyInfo: String, pageInfo: String, hookName: String) {
        guard !selfTestFinished else { return }
        selfTestStage = "verifying quit-pause persistence"
        bridgeQueue.async { [weak self] in
            guard let self = self else { return }
            var resumeBeforeQuit = "kept"
            if initialPaused {
                let r = self.runPythonJSONSync(id: 900_000_097, body: ["id": NSNumber(value: Int64(900_000_097)), "op": "pause", "paused": NSNumber(value: false)])
                resumeBeforeQuit = (extractBool(r["ok"]) == true) ? "resumed" : "skipped"
            } else {
                let r = self.runPythonJSONSync(id: 900_000_097, body: ["id": NSNumber(value: Int64(900_000_097)), "op": "pause", "paused": NSNumber(value: false)])
                resumeBeforeQuit = (extractBool(r["ok"]) == true) ? "false" : "failed"
            }

            let quitOk = self.sendQuitPauseToPython(timeout: 15.0)
            let reopen = self.runPythonJSONSync(id: 900_000_098, body: ["id": NSNumber(value: Int64(900_000_098)), "op": "state"])
            let reopenedPaused = extractBool(reopen["ok"]) == true
                && ((reopen["data"] as? [String: Any]).flatMap { extractBool($0["paused"]) } == true)

            let restore = self.runPythonJSONSync(id: 900_000_100, body: ["id": NSNumber(value: Int64(900_000_100)), "op": "pause", "paused": NSNumber(value: initialPaused)])
            let restored = extractBool(restore["ok"]) == true

            DispatchQueue.main.async {
                guard !self.selfTestFinished else { return }
                if !(quitOk && reopenedPaused) {
                    self.finishSelfTest(success: false, message: "quit-pause persistence failed (quitOk=\(quitOk), reopenedPaused=\(reopenedPaused), pre=\(resumeBeforeQuit))")
                    return
                }
                self.runNativeMenuAndRailSelfTest(
                    pyInfo: "\(pyInfo),quitPausePersisted=true(pre=\(resumeBeforeQuit),restored=\(restored))",
                    pageInfo: pageInfo,
                    hookName: hookName
                )
            }
        }
    }

    private func runNativeMenuAndRailSelfTest(pyInfo: String, pageInfo: String, hookName: String) {
        guard !selfTestFinished else { return }
        selfTestStage = "verifying menu and rail (headless)"

        var lastAction: NativeAction?
        let panel = SidePanel(
            resourceURL: resourceURL,
            headless: true,
            onAction: { action in lastAction = action },
            onLayerChanged: { [weak self] in
                self?.repositionBotQuickIfShown()
                self?.refreshStatusUI()
            }
        )
        wireSidePanelBotCallbacks(panel)
        hideBotQuick()
        sidePanel = panel

        let statusMenu = makeStatusMenu()
        refreshStatusUI()
        let iconReady = makeStatusBarImage(from: resourceURL?.appendingPathComponent("Brand.png")) != nil
        let titles = statusMenu.items.filter { !$0.isSeparatorItem }.map(\.title)
        let hasOpen = titles.contains("打开主窗")
        let hasTempFront = titles.contains("临时前置")
        let hasSideToggle = toggleSideItem != nil
        let hasCompactToggle = titles.contains("展开侧栏")
        let hasTop = titles.contains("侧栏置顶")
        let hasDesktop = titles.contains("贴在桌面")
        let hasExpiry = titles.contains("设置 Gemini 会员到期日") && expiryItem?.action == #selector(openExpiryMenu)
        let hasRefresh = titles.contains("立即刷新") && refreshItem?.action == #selector(refreshMenu)
        let hasPauseToggle = togglePauseItem != nil
        let hasQuit = titles.contains("退出工坊")
        let actionStringsOk = [
            NativeAction.quota.rawValue,
            NativeAction.refresh.rawValue,
            NativeAction.expiry.rawValue,
            NativeAction.rules.rawValue,
            NativeAction.smart.rawValue,
        ] == ["quota", "refresh", "expiry", "rules", "smart"]

        let savedPaused = isPaused
        let savedRunning = runningTaskCount
        let savedPending = pendingTaskCount
        let savedSnapshot = snapshot

        snapshot.applyPythonData([
            "paused": NSNumber(value: false),
            "jobs": [
                ["kind": "running"],
                ["kind": "running"],
                ["kind": "wait"],
                ["kind": "lost"],
                ["kind": "stop"],
                ["kind": "done"],
            ],
            "active": [
                "kinds": ["codex", "agy", "claude", "codebuddy"],
                "r": [NSNumber(value: 0), NSNumber(value: 1), NSNumber(value: 2)],
                "order": [],
                "review": NSNumber(value: -1),
                "old": NSNumber(value: 0),
            ],
        ])
        isPaused = false
        runningTaskCount = snapshot.runningCount ?? 0
        pendingTaskCount = snapshot.pendingCount ?? 0
        refreshStatusUI()
        let pyCountsOk = snapshot.runningCount == 2 && snapshot.pendingCount == 3
            && panel.badgeText == "2"
            && !snapshot.hasWorkPriority
            && (statusInfoItem?.title.contains("运行 2") == true)
            && (statusInfoItem?.title.contains("待处理 3") == true)

        handleNativeMessage([
            "op": "native",
            "action": "status",
            "paused": NSNumber(value: false),
            "count": NSNumber(value: Int64(4)),
            "running": NSNumber(value: Int64(1)),
        ])
        refreshStatusUI()
        let nativeCountsOk = snapshot.runningCount == 1 && snapshot.pendingCount == 4
            && panel.badgeText == "1"
            && (statusInfoItem?.title.contains("运行 1") == true)
            && (statusInfoItem?.title.contains("待处理 4") == true)

        handleNativeMessage([
            "op": "native",
            "action": "status",
            "paused": NSNumber(value: true),
            "count": NSNumber(value: Int64(5)),
            "running": NSNumber(value: Int64(0)),
        ])
        refreshStatusUI()
        let pausedUi = togglePauseItem?.title == "恢复新单"
            && (statusInfoItem?.title.contains("已暂停") == true)
            && panel.isShowingPaused
            && panel.badgeText == ""

        isPaused = false
        snapshot.runningCount = 3
        snapshot.pendingCount = 2
        runningTaskCount = 3
        pendingTaskCount = 2
        refreshStatusUI()
        let runningUi = togglePauseItem?.title == "暂停新单"
            && (statusInfoItem?.title.contains("运行中") == true)
            && !panel.isShowingPaused
            && panel.badgeText == "3"

        let expectedOrder = ["grip", "brand", "lead", "work", "review", "bot", "separator", "tasks", "quota", "settings"]
        let orderOk = panel.arrangedItemIds == expectedOrder

        toggleSidePanelMenu()
        let shown = panel.isPanelVisible && toggleSideItem?.title == "隐藏侧栏"
        toggleSidePanelMenu()
        let hidden = !panel.isPanelVisible && toggleSideItem?.title == "显示侧栏"
        let closeKeepsMenu = windowShouldClose(mainWindow) == false

        toggleSidePanelMenu()
        let screenInfo = panel.effectiveVisibleFrame()
        let vis = screenInfo.visible
        let tol: CGFloat = 14
        func rectFits(_ inner: NSRect, in outer: NSRect) -> Bool {
            inner.minX >= outer.minX - 0.5 && inner.minY >= outer.minY - 0.5
                && inner.maxX <= outer.maxX + 0.5 && inner.maxY <= outer.maxY + 0.5
                && inner.width > 0 && inner.height > 0
        }

        let leftRect = panel.dock(to: .left, animated: false)
        let leftOk = leftRect.size == SidePanel.compactVerticalSize && abs(leftRect.minX - vis.minX) <= tol && panel.allArrangedItemsFitBounds()
        let topRect = panel.dock(to: .top, animated: false)
        let topOk = topRect.size == SidePanel.compactHorizontalSize && abs(vis.maxY - topRect.maxY) <= tol && panel.allArrangedItemsFitBounds()
        let bottomRect = panel.dock(to: .bottom, animated: false)
        let bottomOk = bottomRect.size == SidePanel.compactHorizontalSize && abs(bottomRect.minY - vis.minY) <= tol && panel.allArrangedItemsFitBounds()
        let rightRect = panel.dock(to: .right, animated: false)
        let rightOk = rightRect.size == SidePanel.compactVerticalSize && abs(vis.maxX - rightRect.maxX) <= tol && panel.allArrangedItemsFitBounds()
        let compactSizesOk = SidePanel.compactVerticalSize.width == 54 && SidePanel.compactVerticalSize.height == 350
            && SidePanel.compactHorizontalSize.width == 350 && SidePanel.compactHorizontalSize.height == 54
        let edgesCount = [leftOk, topOk, bottomOk, rightOk].filter { $0 }.count

        toggleCompactMenu()
        let expandedVertOk = !panel.isCompact && toggleCompactItem?.title == "收起侧栏"
            && panel.frame.width > SidePanel.compactVerticalSize.width
            && panel.frame.height >= SidePanel.compactVerticalSize.height
            && rectFits(panel.frame, in: vis)
            && panel.allArrangedItemsFitBounds()
            && panel.roleExpandedTexts.count == 6
            && panel.roleExpandedTexts.contains(where: { $0.contains("Codex") })
        let expLeftRect = panel.dock(to: .left, animated: false)
        let expandedLeftOk = expLeftRect.width > SidePanel.compactVerticalSize.width
            && rectFits(expLeftRect, in: vis)
            && panel.allArrangedItemsFitBounds()
        let expTopRect = panel.dock(to: .top, animated: false)
        let expandedHorizOk = expTopRect.width > SidePanel.compactHorizontalSize.width
            && expTopRect.height == SidePanel.compactHorizontalSize.height
            && expTopRect.width > expTopRect.height
            && rectFits(expTopRect, in: vis)
            && panel.allArrangedItemsFitBounds()
        let expBottomRect = panel.dock(to: .bottom, animated: false)
        let expandedBottomOk = expBottomRect.width > SidePanel.compactHorizontalSize.width
            && rectFits(expBottomRect, in: vis)
            && panel.allArrangedItemsFitBounds()
        panel.dock(to: .right, animated: false)
        panel.triggerGripClickForSelfTest()
        let gripCollapsedOk = panel.isCompact && panel.frame.size == SidePanel.compactVerticalSize
            && toggleCompactItem?.title == "展开侧栏"
        let compactOk = compactSizesOk && expandedVertOk && expandedLeftOk && expandedHorizOk && expandedBottomOk && gripCollapsedOk

        panel.hoverSlot(.lead)
        let hoverLead = panel.activeSlot == .lead && panel.pinnedSlot == nil
            && rectFits(panel.peekWindow.frame, in: vis)
        lastAction = nil
        let leadActionOk = panel.triggerPeekButton(titled: "更换主导") && lastAction == .lead && panel.activeSlot == nil

        panel.clickSlot(.work)
        let workNoSmart = panel.peekVisibleTexts.contains("更换执行") && !panel.peekVisibleTexts.contains("恢复智能分配")
        lastAction = nil
        let workActionOk = panel.triggerPeekButton(titled: "更换执行") && lastAction == .work && panel.activeSlot == nil
        panel.clickSlot(.work)
        snapshot.applyPythonData([
            "active": [
                "kinds": ["codex", "agy", "claude", "codebuddy"],
                "r": [NSNumber(value: 0), NSNumber(value: 1), NSNumber(value: 2)],
                "order": [NSNumber(value: 1), NSNumber(value: 2)],
                "review": NSNumber(value: -1),
                "old": NSNumber(value: 0),
            ],
        ])
        refreshStatusUI()
        let workHasSmart = snapshot.hasWorkPriority && panel.peekVisibleTexts.contains("恢复智能分配")
        lastAction = nil
        let smartActionOk = panel.triggerPeekButton(titled: "恢复智能分配") && lastAction == .smart && panel.activeSlot == nil
        let workOk = workNoSmart && workActionOk && workHasSmart && smartActionOk

        panel.clickSlot(.review)
        let reviewHasBoth = panel.peekVisibleTexts.contains("调整评审分工") && panel.peekVisibleTexts.contains("查看规则")
        lastAction = nil
        let rulesActionOk = panel.triggerPeekButton(titled: "查看规则") && lastAction == .rules && panel.activeSlot == nil
        let reviewOk = reviewHasBoth && rulesActionOk

        panel.hoverSlot(.tasks)
        let taskTexts = panel.peekVisibleTexts.joined(separator: " ")
        let hoverTasks = panel.activeSlot == .tasks && panel.pinnedSlot == nil
            && taskTexts.contains("运行中") && taskTexts.contains("待处理")
            && taskTexts.contains("3") && taskTexts.contains("2")
            && rectFits(panel.peekWindow.frame, in: vis)

        panel.clickSlot(.quota)
        let quotaTexts = panel.peekVisibleTexts.joined(separator: " ")
        let quotaContentOk = panel.activeSlot == .quota && panel.pinnedSlot == .quota
            && quotaTexts.contains("Gemini")
            && quotaTexts.contains("5 小时")
            && quotaTexts.contains("本周")
            && quotaTexts.contains("—")
            && quotaTexts.contains("未知")
            && quotaTexts.contains("其它三家余量未核实")
            && quotaTexts.contains("Codex")
            && quotaTexts.contains("Claude")
            && quotaTexts.contains("CodeBuddy")
            && panel.quotaEmptyBarCount == 2
            && rectFits(panel.peekWindow.frame, in: vis)
        lastAction = nil
        let quotaRefreshOk = panel.triggerPeekButton(titled: "刷新") && lastAction == .refresh && panel.activeSlot == .quota
        lastAction = nil
        let quotaDetailOk = panel.triggerPeekButton(titled: "查看额度明细") && lastAction == .quota && panel.activeSlot == nil
        let quotaOk = quotaContentOk && quotaRefreshOk && quotaDetailOk

        panel.clickSlot(.settings)
        let pinSettings = panel.activeSlot == .settings && panel.pinnedSlot == .settings
        let settingsTexts = panel.peekVisibleTexts
        let settingsNoPause = !settingsTexts.contains("暂停新单") && !settingsTexts.contains("恢复新单")
        let settingsHasControls = settingsTexts.contains("紧凑显示")
            && settingsTexts.contains("空闲淡化")
            && settingsTexts.contains("减少动效")
            && settingsTexts.contains("置顶")
            && settingsTexts.contains("贴在桌面")
            && settingsTexts.contains("临时前置")
            && settingsTexts.contains("打开河狸工坊 →")
            && rectFits(panel.peekWindow.frame, in: vis)
        let reduceMotionToggled = !panel.reduceMotion
            && panel.triggerPeekSwitch(labeled: "减少动效")
            && panel.reduceMotion
        let redExitVisible = panel.hasVisibleRedExitButton && panel.visibleRedExitButtonCount == 1
        panel.hoverSlot(.work)
        let pinBlocksHover = panel.activeSlot == .settings && panel.pinnedSlot == .settings
        lastAction = nil
        let redExitClicked = panel.triggerRedExitForSelfTest() && lastAction == .quit && panel.activeSlot == nil

        panel.clickSlot(.lead)
        let escOk = panel.handleEscape() && panel.activeSlot == nil && panel.pinnedSlot == nil

        panel.clickSlot(.review)
        panel.clickSlot(.review)
        let reclickUnpins = panel.activeSlot == nil && panel.pinnedSlot == nil

        let initTop = panel.alwaysOnTop && panel.level == .floating && !panel.isTempFront
            && toggleTopItem?.state == .on && toggleDesktopItem?.state == .off
            && tempFrontItem?.isEnabled == false
        setDesktopLayerMenu()
        let lowered = !panel.alwaysOnTop && panel.level == SidePanel.desktopLevel
            && panel.level.rawValue < NSWindow.Level.normal.rawValue
            && !panel.isTempFront
            && toggleTopItem?.state == .off && toggleDesktopItem?.state == .on
            && tempFrontItem?.isEnabled == true && tempFrontItem?.title == "临时前置"
        toggleTempFrontMenu()
        let tempRaised = !panel.alwaysOnTop && panel.isTempFront && panel.level == .floating
            && tempFrontItem?.title == "回桌面层"
        panel.clickSlot(.settings)
        let settingsReturnOk = panel.peekWindow.level == .floating
            && panel.triggerPeekButton(titled: "回桌面层")
            && !panel.isTempFront && panel.level == SidePanel.desktopLevel
            && panel.peekWindow.level == SidePanel.desktopLevel
            && tempFrontItem?.title == "临时前置"
        panel.dismissPeek()
        setAlwaysOnTopMenu()
        let raised = panel.alwaysOnTop && !panel.isTempFront && panel.level == .floating
            && toggleTopItem?.state == .on && toggleDesktopItem?.state == .off
        let layerToggle = initTop && lowered && tempRaised && settingsReturnOk && raised

        panel.clickSlot(.settings)
        panel.hidePanel()
        let hideClosesPeek = !panel.isPanelVisible && panel.activeSlot == nil && panel.pinnedSlot == nil

        isPaused = savedPaused
        runningTaskCount = savedRunning
        pendingTaskCount = savedPending
        snapshot = savedSnapshot
        refreshStatusUI()

        let brown = panel.isBrownCapsule
        let menuOk = hasOpen && hasTempFront && hasSideToggle && hasCompactToggle && hasTop && hasDesktop
            && hasExpiry && hasRefresh && hasPauseToggle && hasQuit && actionStringsOk && closeKeepsMenu
        let railOk = brown && orderOk && edgesCount == 4 && compactOk
            && pyCountsOk && nativeCountsOk && pausedUi && runningUi
            && hoverLead && leadActionOk && workOk && reviewOk && hoverTasks && quotaOk
            && pinSettings && settingsNoPause && settingsHasControls && reduceMotionToggled
            && redExitVisible && pinBlocksHover && redExitClicked
            && escOk && reclickUnpins && shown && hidden && hideClosesPeek && layerToggle

        let menuSummary = "items=\(titles.count)[\(titles.joined(separator: "|"))],icon=\(iconReady),closeKeepsMenu=\(closeKeepsMenu),actions=\(actionStringsOk)"
        let railSummary = "brown=\(brown),order=\(orderOk),edges=\(edgesCount)/4(realScreen=\(screenInfo.isReal)),compact=\(compactOk),counts=\(pyCountsOk && nativeCountsOk),roles=\(leadActionOk && workOk && reviewOk),hover=\(hoverLead && hoverTasks),quota=\(quotaOk),pin=\(pinSettings),settings=\(settingsNoPause && settingsHasControls && reduceMotionToggled),redExit=\(redExitVisible),redExitAction=\(redExitClicked),pinBlocksHover=\(pinBlocksHover),esc=\(escOk),reclick=\(reclickUnpins),showHide=\(shown && hidden),hideClosesPeek=\(hideClosesPeek),pauseUi=\(pausedUi && runningUi),layer=\(layerToggle),headless=true"
        let baseOk = menuOk && railOk && iconReady
        let baseMessage = "python=ok(\(pyInfo)) · pages=\(pageInfo) · hook=\(hookName) · menu=\(menuOk ? "ok" : "fail")(\(menuSummary)) · rail=\(railOk ? "ok" : "fail")(\(railSummary))"
        runBotQuickSelfTest(panel: panel, vis: vis, baseOk: baseOk, baseMessage: baseMessage)
    }

    private func runBotQuickSelfTest(panel: SidePanel, vis: NSRect, baseOk: Bool, baseMessage: String) {
        guard !selfTestFinished else { return }
        selfTestStage = "verifying bot quick panel and protocol"

        func rectFits(_ inner: NSRect, in outer: NSRect) -> Bool {
            inner.minX >= outer.minX - 0.5 && inner.minY >= outer.minY - 0.5
                && inner.maxX <= outer.maxX + 0.5 && inner.maxY <= outer.maxY + 0.5
                && inner.width > 0 && inner.height > 0
        }

        let nonRoleOk = PeekSlot.allCases.count == 6
            && snapshot.roleNames.count == 3
            && snapshot.roleTags.count == 3
            && NativeAction.bot.rawValue == "bot"

        let validSamples: [(String, BotQuickAction, String?)] = [
            (#"{"action":"resize","value":"150"}"#, .resize, "150"),
            (#"{"action":"resize","value":"540"}"#, .resize, "540"),
            ("{\"action\":\"sync\"}", .sync, nil),
            ("{\"action\":\"toggle\",\"value\":\"1\"}", .toggle, "1"),
            ("{\"action\":\"mode\",\"value\":\"a'b\\\"\\\\c\"}", .mode, "a'b\"\\c"),
            ("{\"action\":\"target\",\"value\":\"codex\"}", .target, "codex"),
            ("{\"action\":\"save\"}", .save, nil),
            ("{\"action\":\"off\"}", .off, nil),
            ("{\"action\":\"panel\"}", .panel, nil),
            ("{\"action\":\"close\"}", .close, nil),
            ("{\"action\":\"pin\",\"value\":\"1\"}", .pin, "1"),
            ("{\"action\":\"pin\",\"value\":\"0\"}", .pin, "0"),
        ]
        let validParseOk = validSamples.allSatisfy { raw, act, val in
            guard let parsed = BotQuickMessage.parse(body: raw),
                  parsed.action == act,
                  parsed.value == val else {
                return false
            }
            if act == .mode {
                guard let out = parsed.serializedCommandJSON(),
                      let reparsed = BotQuickMessage.parse(body: out) else { return false }
                return reparsed == parsed
            }
            return true
        }
        let invalidSamples: [Any] = [
            #"{"action":"resize","value":"149"}"#,
            #"{"action":"resize","value":"541"}"#,
            #"{"action":"resize","value":"197.0"}"#,
            #"{"action":"resize","value":197}"#,
            #"{"action":"resize"}"#,
            123,
            ["action": "sync"],
            "{broken",
            "{\"action\":\"state\"}",
            "{\"action\":\"exec\"}",
            "{\"action\":\"mode\",\"value\":42}",
            "{\"action\":\"target\",\"value\":[]}",
            "{\"action\":\"pin\"}",
            "{\"action\":\"pin\",\"value\":\"2\"}",
        ]
        let invalidRejectOk = invalidSamples.allSatisfy { BotQuickMessage.parse(body: $0) == nil }
        let stateGuardOk = serializeBotStateJSON(["on": NSNumber(value: true), "items": ["x"]]) != nil
            && serializeBotStateJSON("{\"on\":true}") == nil
            && serializeBotStateJSON([1, 2]) == nil
            && serializeBotStateJSON(NSNull()) == nil
            && serializeBotStateJSON(nil) == nil
        let whitelistOk = validParseOk && invalidRejectOk && stateGuardOk

        hideBotQuick()
        panel.showAndScheduleFade()
        panel.dock(to: .right, animated: false)
        panel.triggerBotHoverForSelfTest(true)
        let hoverOpens = panel.activeSlot == nil && botQuickPanel?.isShown == true
            && botQuickPanel?.isPinned == false && botQuickPanel?.canBecomeKey == false
            && botQuickPanel?.requestedHeight == 197
        panel.triggerBotHoverForSelfTest(false)
        let closeScheduled = botCloseTimer?.isValid == true
        botQuickPanel?.containerView.onHoverChanged?(true)
        let cardKeepsOpen = closeScheduled && botCloseTimer?.isValid == false && panel.isBotQuickOpen
        let resized = handleBotQuickRawBody(#"{"action":"resize","value":"540"}"#)
            && botQuickPanel?.frame.height == min(540, max(1, vis.height - 16))
            && handleBotQuickRawBody(#"{"action":"resize","value":"197"}"#)
        panel.triggerBotClickForSelfTest()
        let clickPins = botQuickPanel?.isShown == true && botQuickPanel?.isPinned == true
        panel.triggerBotClickForSelfTest()
        let secondCloses = botQuickPanel?.isShown == false
        panel.triggerBotHoverForSelfTest(true)
        panel.hoverSlot(.lead)
        let hoverSwitches = panel.activeSlot == .lead && !panel.isBotQuickOpen
        panel.triggerBotHoverForSelfTest(true)
        let escapeCloses = panel.isBotQuickOpen && panel.handleEscape() && !panel.isBotQuickOpen
        panel.triggerBotHoverForSelfTest(false)

        panel.clickSlot(.review)
        let prePeekOpen = panel.activeSlot == .review && panel.pinnedSlot == .review
        panel.triggerBotClickForSelfTest()
        let botDismissesPeek = prePeekOpen
            && botQuickPanel?.isShown == true
            && panel.isBotQuickOpen
            && panel.activeSlot == nil
            && panel.pinnedSlot == nil

        panel.hoverSlot(.lead)
        let hoverBlockedWhileBotOpen = botQuickPanel?.isShown == true && panel.activeSlot == nil

        var botEdgesOk = true
        for edge in [DockEdge.right, .left, .top, .bottom] {
            let rRect = panel.dock(to: edge, animated: false)
            guard let qRect = botQuickPanel?.frame else {
                botEdgesOk = false
                break
            }
            if !rectFits(qRect, in: vis) {
                botEdgesOk = false
            }
            if vis.width >= 460 && vis.height >= 640 && !rRect.intersection(qRect).isEmpty {
                botEdgesOk = false
            }
        }

        panel.clickSlot(.lead)
        let slotClickDismissesBot = botQuickPanel?.isShown != true
            && !panel.isBotQuickOpen
            && panel.activeSlot == .lead
        handleNativeMessage(["op": "native", "action": "botQuick"])
        let nativeBotQuickOpens = botQuickPanel?.isShown == true && botQuickPanel?.isPinned == true
            && panel.isBotQuickOpen
            && panel.activeSlot == nil
        panel.triggerBotClickForSelfTest()
        let reclickClosesBot = botQuickPanel?.isShown != true && !panel.isBotQuickOpen
        panel.triggerBotClickForSelfTest()
        panel.hidePanel()
        let hideRailClosesBot = botQuickPanel?.isShown != true && !panel.isBotQuickOpen

        let uiOk = nonRoleOk && hoverOpens && cardKeepsOpen && resized && clickPins && secondCloses && hoverSwitches
            && escapeCloses && botDismissesPeek && hoverBlockedWhileBotOpen
            && botEdgesOk && slotClickDismissesBot && nativeBotQuickOpens && reclickClosesBot && hideRailClosesBot

        let quick = ensureBotQuickPanel()
        quick.ensureLoadedIfNeeded()
        let isolatedController = quick.webView.configuration.userContentController !== webView.configuration.userContentController

        func waitForQuickLoaded(_ attemptsLeft: Int) {
            guard !self.selfTestFinished else { return }
            if quick.isWebLoaded {
                self.executeBotQuickBridgeChecks(
                    panel: panel,
                    quick: quick,
                    isolatedController: isolatedController,
                    whitelistOk: whitelistOk,
                    uiOk: uiOk,
                    baseOk: baseOk,
                    baseMessage: baseMessage
                )
                return
            }
            if attemptsLeft <= 0 {
                self.finishSelfTest(success: false, message: "\(baseMessage) · bot=fail(quickWebViewLoadTimeout)")
                return
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.03) {
                waitForQuickLoaded(attemptsLeft - 1)
            }
        }
        waitForQuickLoaded(60)
    }

    private func executeBotQuickBridgeChecks(
        panel: SidePanel,
        quick: BotQuickPanel,
        isolatedController: Bool,
        whitelistOk: Bool,
        uiOk: Bool,
        baseOk: Bool,
        baseMessage: String
    ) {
        let strictBot = CommandLine.arguments.contains("--bot-test")
        let botIconReady = makeStatusBarImage(from: resourceURL?.appendingPathComponent("Bot.png")) != nil
        let botHtmlLoaded = quick.loadedRealHTML && !quick.loadFailed

        let runSpyRoundTrip: (Bool) -> Void = { [weak self] strictLiveOk in
            guard let self = self, !self.selfTestFinished else { return }
            let setupMainSpy = """
            window.__botSelfTestOrigCmd = window.botCommand;
            window.__botSelfTestOrigNative = window.nativeAction;
            window.__botSelfTestCmds = [];
            window.__botSelfTestPanelHits = 0;
            window.botCommand = (cmd) => { window.__botSelfTestCmds.push(cmd); };
            window.nativeAction = (act) => {
                if (act === 'bot') { window.__botSelfTestPanelHits += 1; return; }
                if (typeof window.__botSelfTestOrigNative === 'function') return window.__botSelfTestOrigNative(act);
            };
            return true;
            """
            self.webView.callAsyncJavaScript(setupMainSpy, arguments: [:], in: nil, in: .page) { mainSetupRes in
                guard !self.selfTestFinished else { return }
                if case .failure(let err) = mainSetupRes {
                    self.finishSelfTest(success: false, message: "\(baseMessage) · bot=fail(mainSpy:\(formatJSError(err)))")
                    return
                }
                let setupQuickSpy = """
                window.__botSelfTestOrigSync = window.botSync;
                window.__botSelfTestStates = [];
                window.botSync = (st) => { window.__botSelfTestStates.push(st); };
                const hasHandler = !!(window.webkit && window.webkit.messageHandlers && typeof window.webkit.messageHandlers.botQuick?.postMessage === 'function');
                const noBeaver = !(window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.beaver);
                let popupBlocked = false;
                try { popupBlocked = (window.open('https://example.com') === null); } catch (_) { popupBlocked = true; }
                const errs = Array.isArray(window.__botQuickTestErrors) ? window.__botQuickTestErrors.slice(0, 5) : [];
                return { hasHandler, noBeaver, popupBlocked, errs };
                """
                quick.webView.callAsyncJavaScript(setupQuickSpy, arguments: [:], in: nil, in: .page) { quickSetupRes in
                    guard !self.selfTestFinished else { return }
                    guard case .success(let qVal) = quickSetupRes,
                          let qInfo = qVal as? [String: Any] else {
                        self.finishSelfTest(success: false, message: "\(baseMessage) · bot=fail(quickSpySetup)")
                        return
                    }
                    let hasHandler = extractBool(qInfo["hasHandler"]) == true
                    let noBeaver = extractBool(qInfo["noBeaver"]) == true
                    let popupBlocked = extractBool(qInfo["popupBlocked"]) == true
                    let quickErrs = (qInfo["errs"] as? [String]) ?? []

                    // 1) Deferred sync before main webView is ready
                    self.hideBotQuick()
                    self.pendingBotCommandJSONs.removeAll()
                    self.isWebReady = false
                    self.openBotQuick(pinned: false)
                    let queuedWhileUnready = self.pendingBotCommandJSONs.count == 1
                    self.isWebReady = true
                    self.flushPendingBotCommands()

                    // 2) Main -> Quick botState forwarding (reject non-object string, forward object)
                    self.handleNativeMessage(["op": "native", "action": "botState", "state": "invalid"])
                    self.handleNativeMessage([
                        "op": "native",
                        "action": "botState",
                        "state": ["probe": "ok", "flag": NSNumber(value: true)],
                    ])

                    // 3) Quick -> Main messages: toggle/mode/target keep open; pin=1 keeps open on save
                    let step1Script = """
                    const post = (o) => window.webkit.messageHandlers.botQuick.postMessage(JSON.stringify(o));
                    post({ action: 'resize', value: '197' });
                    post({ action: 'toggle', value: '1' });
                    post({ action: 'mode', value: "m'1\\"\\\\z" });
                    post({ action: 'target', value: 'codex' });
                    post({ action: 'rpc', value: 'blocked' });
                    post({ action: 'mode', value: 99 });
                    post({ action: 'pin', value: '1' });
                    post({ action: 'save', value: 's1' });
                    await new Promise(r => setTimeout(r, 45));
                    return true;
                    """
                    quick.webView.callAsyncJavaScript(step1Script, arguments: [:], in: nil, in: .page) { _ in
                        guard !self.selfTestFinished else { return }
                        let stayedOpenOnModeAndPinnedSave = quick.isPinned && quick.isShown

                        // 4) Unpin + off closes window
                        let step2Script = """
                        const post = (o) => window.webkit.messageHandlers.botQuick.postMessage(JSON.stringify(o));
                        post({ action: 'pin', value: '0' });
                        post({ action: 'off' });
                        await new Promise(r => setTimeout(r, 45));
                        return true;
                        """
                        quick.webView.callAsyncJavaScript(step2Script, arguments: [:], in: nil, in: .page) { _ in
                            guard !self.selfTestFinished else { return }
                            let closedOnUnpinnedOff = !quick.isPinned && !quick.isShown

                            // 5) Repeat show triggers proactive sync; explicit close works even when pinned
                            self.openBotQuick(pinned: false)
                            let step3Script = """
                            const post = (o) => window.webkit.messageHandlers.botQuick.postMessage(JSON.stringify(o));
                            post({ action: 'pin', value: '1' });
                            post({ action: 'close' });
                            await new Promise(r => setTimeout(r, 45));
                            return true;
                            """
                            quick.webView.callAsyncJavaScript(step3Script, arguments: [:], in: nil, in: .page) { _ in
                                guard !self.selfTestFinished else { return }
                                let explicitCloseOverridesPin = quick.isPinned && !quick.isShown
                                quick.setPinned(false)

                                // 6) Panel action closes quick window and calls nativeAction('bot')
                                self.openBotQuick(pinned: false)
                                let step4Script = """
                                window.webkit.messageHandlers.botQuick.postMessage(JSON.stringify({ action: 'panel' }));
                                await new Promise(r => setTimeout(r, 45));
                                return true;
                                """
                                quick.webView.callAsyncJavaScript(step4Script, arguments: [:], in: nil, in: .page) { _ in
                                    guard !self.selfTestFinished else { return }
                                    let panelClosedQuick = !quick.isShown

                                    let collectQuick = """
                                    const states = window.__botSelfTestStates || [];
                                    window.botSync = window.__botSelfTestOrigSync;
                                    delete window.__botSelfTestOrigSync;
                                    delete window.__botSelfTestStates;
                                    return states;
                                    """
                                    quick.webView.callAsyncJavaScript(collectQuick, arguments: [:], in: nil, in: .page) { qStatesRes in
                                        let collectMain = """
                                        const out = {
                                            cmds: window.__botSelfTestCmds || [],
                                            panelHits: window.__botSelfTestPanelHits || 0
                                        };
                                        window.botCommand = window.__botSelfTestOrigCmd;
                                        window.nativeAction = window.__botSelfTestOrigNative;
                                        delete window.__botSelfTestOrigCmd;
                                        delete window.__botSelfTestOrigNative;
                                        delete window.__botSelfTestCmds;
                                        delete window.__botSelfTestPanelHits;
                                        return out;
                                        """
                                        self.webView.callAsyncJavaScript(collectMain, arguments: [:], in: nil, in: .page) { mOutRes in
                                            guard !self.selfTestFinished else { return }
                                            self.hideBotQuick()
                                            self.lastBotStateJSON = nil
                                            panel.hidePanel()

                                            let states = (try? qStatesRes.get()) as? [[String: Any]] ?? []
                                            let probes = states.filter { $0.keys.contains("probe") }
                                            let stateFwdOk = probes.count == 1
                                                && (probes[0]["probe"] as? String) == "ok"
                                                && extractBool(probes[0]["flag"]) == true

                                            let mDict = (try? mOutRes.get()) as? [String: Any] ?? [:]
                                            let cmds = (mDict["cmds"] as? [[String: Any]]) ?? []
                                            let panelHits = extractInt64(mDict["panelHits"]) ?? 0
                                            let actions = cmds.compactMap { $0["action"] as? String }
                                            let syncCount = actions.filter { $0 == "sync" }.count
                                            let modeVal = cmds.first(where: { ($0["action"] as? String) == "mode" })?["value"] as? String
                                            let targetVal = cmds.first(where: { ($0["action"] as? String) == "target" })?["value"] as? String
                                            let saveVal = cmds.first(where: { ($0["action"] as? String) == "save" })?["value"] as? String
                                            let hasOff = actions.contains("off")
                                            let hasToggle = actions.contains("toggle")
                                            let noForbiddenForwarded = !actions.contains("rpc")
                                                && !actions.contains("resize")
                                                && !actions.contains("pin")
                                                && !actions.contains("close")
                                                && !actions.contains("panel")
                                                && cmds.filter({ ($0["action"] as? String) == "mode" }).count == 1

                                            let cmdsOk = syncCount >= 3
                                                && hasToggle
                                                && modeVal == "m'1\"\\z"
                                                && targetVal == "codex"
                                                && saveVal == "s1"
                                                && hasOff
                                                && noForbiddenForwarded
                                                && panelHits == 1

                                            let isolationOk = isolatedController && hasHandler && noBeaver && popupBlocked && quickErrs.isEmpty
                                            let lifecycleOk = queuedWhileUnready
                                                && stayedOpenOnModeAndPinnedSave
                                                && closedOnUnpinnedOff
                                                && explicitCloseOverridesPin
                                                && panelClosedQuick
                                            let strictResourcesOk = !strictBot || (botIconReady && botHtmlLoaded && strictLiveOk)
                                            let botOk = whitelistOk && uiOk && isolationOk && stateFwdOk && cmdsOk && lifecycleOk && strictResourcesOk

                                            let botSummary = "ui=\(uiOk),whitelist=\(whitelistOk),isolation=\(isolationOk),stateFwd=\(stateFwdOk),cmds=\(cmdsOk)(syncs=\(syncCount)),lifecycle=\(lifecycleOk),icon=\(botIconReady),html=\(botHtmlLoaded ? "loaded" : "fallback"),strict=\(strictBot ? (strictResourcesOk ? "ok" : "fail") : "off")"
                                            self.finishSelfTest(
                                                success: baseOk && botOk,
                                                message: "\(baseMessage) · bot=\(botOk ? "ok" : "fail")(\(botSummary))"
                                            )
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }

        if !strictBot {
            runSpyRoundTrip(true)
            return
        }

        // Strict --bot-test mode: verify real integrated panel.html <-> bot-quick.html hooks before spy check
        let checkMainHook = "return typeof window.botCommand === 'function';"
        webView.callAsyncJavaScript(checkMainHook, arguments: [:], in: nil, in: .page) { [weak self] mRes in
            guard let self = self, !self.selfTestFinished else { return }
            let mainHasBotCommand = (try? mRes.get()).flatMap(extractBool) == true
            let checkQuickHook = "return typeof window.botSync === 'function' && (!Array.isArray(window.__botQuickTestErrors) || window.__botQuickTestErrors.length === 0);"
            quick.webView.callAsyncJavaScript(checkQuickHook, arguments: [:], in: nil, in: .page) { qRes in
                guard !self.selfTestFinished else { return }
                let quickHasBotSync = (try? qRes.get()).flatMap(extractBool) == true
                guard mainHasBotCommand && quickHasBotSync else {
                    runSpyRoundTrip(false)
                    return
                }
                self.lastBotStateJSON = nil
                self.openBotQuick(pinned: false)
                func waitLiveState(_ left: Int) {
                    guard !self.selfTestFinished else { return }
                    if self.lastBotStateJSON != nil {
                        runSpyRoundTrip(true)
                        return
                    }
                    if left <= 0 {
                        runSpyRoundTrip(false)
                        return
                    }
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.05) {
                        waitLiveState(left - 1)
                    }
                }
                waitLiveState(30)
            }
        }
    }

    private func finishSelfTest(success: Bool, message: String) {
        guard isSelfTest, !selfTestFinished else { return }
        selfTestFinished = true
        selfTestTimer?.invalidate()
        selfTestTimer = nil
        teardownBotQuick()
        terminateActiveProcess()
        if let token = selfTestActivity {
            ProcessInfo.processInfo.endActivity(token)
            selfTestActivity = nil
        }
        if success {
            let line = message.isEmpty ? "SELF-TEST OK\n" : "SELF-TEST OK: \(message)\n"
            fputs(line, stdout)
            fflush(stdout)
            fflush(stderr)
            exit(0)
        } else {
            fputs("SELF-TEST FAIL: \(message)\n", stderr)
            fflush(stdout)
            fflush(stderr)
            exit(1)
        }
    }

    // MARK: - WKNavigationDelegate

    func webView(
        _ webView: WKWebView,
        decidePolicyFor navigationAction: WKNavigationAction,
        decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
    ) {
        if navigationAction.shouldPerformDownload {
            decisionHandler(.cancel)
            return
        }
        guard webView === self.webView,
              navigationAction.targetFrame?.isMainFrame == true,
              let urlStr = navigationAction.request.url?.absoluteString else {
            decisionHandler(.cancel)
            return
        }
        if allowInitialLoad && navigationAction.navigationType == .other && urlStr == "about:blank" {
            allowInitialLoad = false
            decisionHandler(.allow)
            return
        }
        if urlStr.hasPrefix("about:blank#") {
            decisionHandler(.allow)
            return
        }
        decisionHandler(.cancel)
    }

    func webView(
        _ webView: WKWebView,
        decidePolicyFor navigationResponse: WKNavigationResponse,
        decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void
    ) {
        guard webView === self.webView,
              navigationResponse.isForMainFrame,
              navigationResponse.canShowMIMEType,
              let urlStr = navigationResponse.response.url?.absoluteString,
              (urlStr == "about:blank" || urlStr.hasPrefix("about:blank#")) else {
            decisionHandler(.cancel)
            return
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        allowInitialLoad = false
        if navigation === initialNavigation {
            initialNavigation = nil
        }
        if isSelfTest && !selfTestStarted {
            selfTestStage = "waiting for ready"
        }
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        guard navigation === initialNavigation else { return }
        allowInitialLoad = false
        initialNavigation = nil
        handleLoadFailure("页面加载失败: \(error.localizedDescription)")
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        guard navigation === initialNavigation else { return }
        allowInitialLoad = false
        initialNavigation = nil
        handleLoadFailure("页面加载失败: \(error.localizedDescription)")
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        webLoadFailed = true
        isWebReady = false
        if isSelfTest {
            finishSelfTest(success: false, message: "web content process terminated")
        }
    }

    // MARK: - WKUIDelegate

    func webView(
        _ webView: WKWebView,
        createWebViewWith configuration: WKWebViewConfiguration,
        for navigationAction: WKNavigationAction,
        windowFeatures: WKWindowFeatures
    ) -> WKWebView? {
        nil
    }

    func webView(
        _ webView: WKWebView,
        runOpenPanelWith parameters: WKOpenPanelParameters,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping ([URL]?) -> Void
    ) {
        completionHandler(nil)
    }

    func webView(
        _ webView: WKWebView,
        runJavaScriptAlertPanelWithMessage message: String,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping () -> Void
    ) {
        guard !isSelfTest, frame.isMainFrame else {
            completionHandler()
            return
        }
        showMainWindow()
        let alert = NSAlert()
        alert.messageText = message
        alert.addButton(withTitle: "确定")
        alert.beginSheetModal(for: mainWindow) { _ in
            completionHandler()
        }
    }

    func webView(
        _ webView: WKWebView,
        runJavaScriptConfirmPanelWithMessage message: String,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping (Bool) -> Void
    ) {
        guard !isSelfTest, frame.isMainFrame else {
            completionHandler(false)
            return
        }
        showMainWindow()
        let alert = NSAlert()
        alert.messageText = message
        alert.addButton(withTitle: "确定")
        alert.addButton(withTitle: "取消")
        alert.beginSheetModal(for: mainWindow) { response in
            completionHandler(response == .alertFirstButtonReturn)
        }
    }

    func webView(
        _ webView: WKWebView,
        runJavaScriptTextInputPanelWithPrompt prompt: String,
        defaultText: String?,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping (String?) -> Void
    ) {
        guard !isSelfTest, frame.isMainFrame else {
            completionHandler(nil)
            return
        }
        showMainWindow()
        let alert = NSAlert()
        alert.messageText = prompt
        let input = NSTextField(frame: NSRect(x: 0, y: 0, width: 260, height: 24))
        input.stringValue = defaultText ?? ""
        alert.accessoryView = input
        alert.addButton(withTitle: "确定")
        alert.addButton(withTitle: "取消")
        alert.window.initialFirstResponder = input
        alert.beginSheetModal(for: mainWindow) { response in
            completionHandler(response == .alertFirstButtonReturn ? input.stringValue : nil)
        }
    }
}

private extension AppDelegate {
    func runPreviewProbe(_ root:URL) {
        Task { @MainActor in
            var results=[String:Any]()
            func write(_ name:String,_ value:Any) {
                results[name]=value
                do {
                    let bytes=try JSONSerialization.data(withJSONObject:results,options:[.prettyPrinted,.sortedKeys])
                    let temp=root.appendingPathComponent(".probe-"+UUID().uuidString)
                    try bytes.write(to:temp,options:.withoutOverwriting)
                    let dest=root.appendingPathComponent("probe.json")
                    guard rename(temp.path,dest.path)==0 else { throw CocoaError(.fileWriteUnknown) }
                } catch {
                    FileHandle.standardError.write(Data(("probe receipt failed: "+String(describing:error)+"\n").utf8))
                    exit(3)
                }
            }
            func wait(_ ms:UInt64=340) async {try? await Task.sleep(nanoseconds:ms*1000000)}
            @MainActor func shot(_ win:NSWindow,_ name:String) async throws {
                await wait()
                let p=Process()
                p.executableURL=URL(fileURLWithPath:"/usr/sbin/screencapture")
                p.arguments=["-x","-o","-l"+String(win.windowNumber),root.appendingPathComponent(name+".png").path]
                try p.run()
                p.waitUntilExit()
                write(name,["width":win.frame.width,"height":win.frame.height,"visible":win.isVisible,"capture":p.terminationStatus] as [String:Any])
            }
            @MainActor func stage(_ v:WKWebView,_ name:String) async throws {
                let result: Any? = try await withCheckedThrowingContinuation { continuation in
                    v.callAsyncJavaScript("return await window.v3Check(stage)",arguments:["stage":name],in:nil,in:.page) { r in
                        switch r {
                        case .success(let value): continuation.resume(returning:value)
                        case .failure(let e): continuation.resume(throwing:e)
                        }
                    }
                }
                write("check-"+name,result ?? "nil")
            }
            do {
                for _ in 0..<100 { if isWebReady {break}; await wait(100) }
                guard isWebReady,let bar=sidePanel,let main=mainWindow else{throw CocoaError(.fileReadCorruptFile)}
                bar.setCompactMode(true)
                try await shot(main,"01-home")
                try await shot(bar,"02-compact")
                bar.triggerGripClickForSelfTest()
                await wait()
                try await shot(bar,"03-wide")
                let visible = bar.effectiveVisibleFrame().visible
                var edges = [String:Bool]()
                var shortOK = true
                for edge: DockEdge in [.left,.top,.bottom,.right] {
                    let rect=bar.dock(to:edge,animated:false)
                    edges[edge.rawValue]=visible.contains(rect)
                    let short=NSRect(x:12,y:31,width:640,height:240)
                    let rail=NSRect(x:12,y:31,width:54,height:220)
                    let fit=BotQuickPanel.computeFrame(edge:edge,anchorRect:rail,railFrame:rail,visibleFrame:short,requestedHeight:540)
                    shortOK = shortOK && short.contains(fit) && fit.height >= 150
                }
                write("edges",edges);write("short",shortOK)
                try await stage(webView,"main")
                await wait(450)
                try await shot(main,"04-roster")
                hideMainWindow()
                await wait()
                write("independent",bar.isVisible && !main.isVisible)
                bar.triggerBotClickForSelfTest()
                await wait(1000)
                guard let q=botQuickPanel,q.isShown else {throw CocoaError(.fileNoSuchFile)}
                try await stage(q.webView,"quick")
                try await shot(q,"05-quick")
                try await stage(q.webView,"menu")
                try await shot(q,"06-menu")
                try await stage(q.webView,"edit")
                await wait(950)
                try await shot(q,"07-saved")
                try await stage(webView,"saved")
                hideBotQuick()
                showMainWindow()
                try await shot(main,"08-saved")
                for n in ["roles","members","tasks","rules","home"] {
                    try await stage(webView,n)
                    try await shot(main,"page-"+n)
                }
                if ProcessInfo.processInfo.environment["BEAVER_CHECK_CHAT"]=="1" {
                    openPreviewChat()
                    let pidFile=dataDirURL.appendingPathComponent("协作/原聊天/pid")
                    for _ in 0..<240 {
                        if FileManager.default.fileExists(atPath:pidFile.path) {break}
                        await wait(100)
                    }
                    guard FileManager.default.fileExists(atPath:pidFile.path),let p=chatProcess,p.isRunning else {throw CocoaError(.fileReadUnknown)}
                    write("chatLaunched",true)
                    for _ in 0..<750 {
                        if !p.isRunning {break}
                        await wait(100)
                    }
                    guard !p.isRunning,p.terminationStatus==0 else{throw CocoaError(.fileReadCorruptFile)}
                    write("chatExit",true)
                }
                write("finished",true)
                terminateNow()
            } catch {
                write("error",String(describing:error))
                exit(4)
            }
        }
    }
}

#if !BEAVER_TESTING
signal(SIGPIPE, SIG_IGN)
private let app = NSApplication.shared
private let delegate = AppDelegate()
app.delegate = delegate
app.run()
#else
private struct BeaverAppTestHooks {
    var headless = true
    var confirmExit: (() -> Bool)?
    var onLoadFailureAlert: ((String) -> Bool)?
    var onQuitFailureAlert: (() -> Void)?
    var onTerminateNow: (() -> Void)?
    var onActivateApp: (() -> Void)?
    var onShowMainWindow: (() -> Void)?
    var onHideMainWindow: (() -> Void)?
    var onDeminiaturizeMainWindow: (() -> Void)?
    var onToggleFullScreen: (() -> Void)?
    var isMainWindowVisible: (() -> Bool)?
    var isMainWindowMiniaturized: (() -> Bool)?
    var isMainWindowFullScreen: (() -> Bool)?
    var getMainWindowFrame: (() -> NSRect)?
    var setMainWindowFrame: ((NSRect) -> Void)?
    var callWebQuit: ((@escaping (Bool) -> Void) -> Void)?
    var pythonRunner: ((Int64, String, Data, TimeInterval) -> [String: Any])?
    var pythonEnvOverride: [String: String]?
    var onSendReply: (([String: Any]) -> Void)?
    var onBotCommandJSON: ((String) -> Void)?
    var onBotSyncJSON: ((String) -> Void)?
    var nowUptime: (() -> TimeInterval)?
    var webQuitTimeout: TimeInterval = 2.0
    var hungCancelDelay: TimeInterval = 1.5
    var quitPauseTimeout: TimeInterval = 5.0
    var bridgeQuitTimeout: TimeInterval = 25.0
}
#endif
