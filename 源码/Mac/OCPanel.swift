import AppKit
import Darwin
import Foundation
import SwiftUI

// MARK: - Palette (aligned with Showcase.swift & ScopePicker.swift)

private enum OCPalette {
    static let ink = Color(red: 0.17, green: 0.19, blue: 0.19)
    static let subInk = Color(red: 0.41, green: 0.36, blue: 0.30)
    static let forest = Color(red: 0.10, green: 0.34, blue: 0.29)
    static let parchment = Color(red: 0.975, green: 0.968, blue: 0.945)
    static let rust = Color(red: 0.72, green: 0.32, blue: 0.12)
    static let amber = Color(red: 0.65, green: 0.42, blue: 0.08)
    static let sidebarBg = Color(red: 0.933, green: 0.944, blue: 0.924)
    static let hairline = Color(red: 0.17, green: 0.19, blue: 0.19).opacity(0.09)
}

// MARK: - Models & Scope Codec

enum OCPanelAction: String {
    case status
    case confirm
    case off
    case pause
    case resume
    case closeRun = "closerun"

    enum ParseResult {
        case none
        case valid(OCPanelAction)
        case invalid(String)
    }

    static func parseEnvironment(_ env: [String: String] = ProcessInfo.processInfo.environment) -> ParseResult {
        guard let raw = env["OC_PANEL_ACTION"] else { return .none }
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return .none }
        guard let action = OCPanelAction(rawValue: trimmed.lowercased()) else {
            return .invalid(trimmed)
        }
        return .valid(action)
    }
}

struct OCJobItem: Identifiable, Equatable {
    var id: String
    var plan: String
    var sid: String
    var turn: String
    var phase: String
    var receipt: String
    var ids: [String]
}

struct OCBudgetStatus: Equatable {
    static let requestLimit = 25

    var count: Int = 0
    var failures: Int = 0
    var pending: Int = 0
    var paused: Bool = false
    var stopped: Bool = false
    var reason: String = ""
    var warning: String = ""
    var leadName: String = ""
    var workerName: String = ""
    var modeLabel: String = ""
    var notice: String = ""

    var trimmedReason: String { reason.trimmingCharacters(in: .whitespacesAndNewlines) }
    var trimmedWarning: String { warning.trimmingCharacters(in: .whitespacesAndNewlines) }
    var trimmedLeadName: String { leadName.trimmingCharacters(in: .whitespacesAndNewlines) }
    var trimmedWorkerName: String { workerName.trimmingCharacters(in: .whitespacesAndNewlines) }
    var trimmedModeLabel: String { modeLabel.trimmingCharacters(in: .whitespacesAndNewlines) }
    var trimmedNotice: String { notice.trimmingCharacters(in: .whitespacesAndNewlines) }
}

struct OCPanelStatus: Equatable {
    var enabled: Bool = false
    var grant: String = ""
    var hasScope: Bool = false
    var scope: ScopeDraft = OCScopeCodec.defaultScope
    var jobs: [OCJobItem] = []
    var pending: Int = 0
    var inflight: Int = 0
    var tickets: Int = 0
    var budget: OCBudgetStatus? = nil
    var rawJSON: String = ""
}

enum OCScopeCodec {
    /// Interface default 10 fields from 接口.md.
    static var defaultScope: ScopeDraft {
        ScopeDraft(
            other: false,
            mode: "split",
            sort: "workshop",
            review: "local",
            only: "workshop",
            parts: 1,
            parallel: 1,
            calls: 1,
            repair: false,
            extend: false
        )
    }

    static func normalize(_ input: ScopeDraft) -> ScopeDraft {
        var s = input
        if !["split", "fill", "only"].contains(s.mode) { s.mode = "split" }
        s.sort = (s.sort == "local") ? "local" : "workshop"
        s.review = (s.review == "workshop") ? "workshop" : "local"
        s.only = (s.only == "local") ? "local" : "workshop"
        s.parts = min(max(s.parts, 1), 6)
        s.parallel = min(max(s.parallel, 1), s.parts, 3)
        s.calls = min(max(s.calls, s.parts), 12)
        return s
    }

    static func decode(from dict: [String: Any], base: ScopeDraft = defaultScope) -> ScopeDraft {
        var s = base
        if let v = flexBool(dict["other"]) { s.other = v }
        if let v = flexString(dict["mode"]), !v.isEmpty { s.mode = v }
        if let v = flexString(dict["sort"]), !v.isEmpty { s.sort = v }
        if let v = flexString(dict["review"]), !v.isEmpty { s.review = v }
        if let v = flexString(dict["only"]), !v.isEmpty { s.only = v }
        if let v = flexInt(dict["parts"]) { s.parts = v }
        if let v = flexInt(dict["parallel"]) { s.parallel = v }
        if let v = flexInt(dict["calls"]) { s.calls = v }
        if let v = flexBool(dict["repair"]) { s.repair = v }
        if let v = flexBool(dict["extend"]) { s.extend = v }
        return normalize(s)
    }

    static func encodePayload(_ input: ScopeDraft) throws -> Data {
        let s = normalize(input)
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        return try encoder.encode(s)
    }

    static func summary(_ raw: ScopeDraft, budget: OCBudgetStatus? = nil) -> (modeTitle: String, detail: String, quota: String) {
        let s = normalize(raw)
        let modeTitle: String
        let detail: String
        if !s.other {
            modeTitle = "未用旧工具 · 工坊安排"
            if let budget {
                let target = budget.trimmedWorkerName.isEmpty ? "指定执行成员" : budget.trimmedWorkerName
                detail = "获准的两位编号文字整理直接由河狸工坊按限额派给 \(target)。"
            } else {
                detail = "获准的两位编号文字整理直接由河狸工坊按限额派给本机模拟执行。"
            }
        } else {
            switch s.mode {
            case "fill":
                modeTitle = "旧工具没接，工坊补位"
                detail = "原工具已接手则工坊不派；仅在确认未派时补一次，状态不明暂停不补发。"
            case "only":
                if s.only == "local" {
                    modeTitle = "只用原工具（工坊不派）"
                    detail = "按你的选择由原工具统一安排，工坊不主动发单，也不替你关闭原工具。"
                } else {
                    modeTitle = "只用河狸工坊安排"
                    detail = "由河狸工坊统一调度；工坊不替你修改或关闭原工具。"
                }
            default:
                let sortWho = s.sort == "local" ? "原工具" : "河狸工坊"
                let reviewWho = s.review == "workshop" ? "河狸工坊" : "原工具"
                modeTitle = "两边分着做"
                detail = "整理留言：\(sortWho) · 核稿：\(reviewWho) · 改句自己做（不外派）。"
            }
        }
        let repairText = s.repair ? "含原人补1次" : "不补做"
        let extendText = s.extend ? "续时已开" : "未开续时"
        let quota = "最多 \(s.parts) 份 · \(s.parallel) 并发 · 总发 \(s.calls) 次（\(repairText)）· \(extendText)"
        return (modeTitle, detail, quota)
    }

    static func flexString(_ value: Any?) -> String? {
        if let s = value as? String { return s }
        if let n = value as? NSNumber {
            if CFGetTypeID(n) == CFBooleanGetTypeID() { return n.boolValue ? "true" : "false" }
            return n.stringValue
        }
        return nil
    }

    static func flexInt(_ value: Any?) -> Int? {
        if let n = value as? NSNumber {
            if CFGetTypeID(n) == CFBooleanGetTypeID() { return nil }
            return n.intValue
        }
        if let s = value as? String, let i = Int(s.trimmingCharacters(in: .whitespacesAndNewlines)) {
            return i
        }
        return nil
    }

    static func flexBool(_ value: Any?) -> Bool? {
        if let n = value as? NSNumber, CFGetTypeID(n) == CFBooleanGetTypeID() {
            return n.boolValue
        }
        if let b = value as? Bool { return b }
        if let s = value as? String {
            switch s.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
            case "true", "1": return true
            case "false", "0": return false
            default: return nil
            }
        }
        return nil
    }
}

// MARK: - HTTP Client (Loopback-only, X-Panel-Key)

enum OCPanelError: LocalizedError {
    case missingConfig(String)
    case nonLoopbackURL(String)
    case server(Int, String)
    case invalidResponse(String)
    case transport(String)

    var errorDescription: String? {
        switch self {
        case .missingConfig(let msg): return msg
        case .nonLoopbackURL(let msg): return msg
        case .server(_, let msg): return msg
        case .invalidResponse(let msg): return msg
        case .transport(let msg): return msg
        }
    }
}

final class OCPanelHTTPClient: Sendable {
    let baseURL: URL?
    let panelKey: String
    let configError: OCPanelError?
    private let session: URLSession

    init(env: [String: String] = ProcessInfo.processInfo.environment) {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.requestCachePolicy = .reloadIgnoringLocalAndRemoteCacheData
        cfg.urlCache = nil
        cfg.httpCookieStorage = nil
        cfg.httpShouldSetCookies = false
        cfg.connectionProxyDictionary = [:]
        cfg.timeoutIntervalForRequest = 10
        cfg.timeoutIntervalForResource = 15
        self.session = URLSession(configuration: cfg)

        let rawURL = (env["BEAVER_PANEL_URL"] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let rawKey = (env["BEAVER_PANEL_KEY"] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        self.panelKey = rawKey

        if rawURL.isEmpty || rawKey.isEmpty {
            self.baseURL = nil
            self.configError = .missingConfig("缺少 BEAVER_PANEL_URL 或 BEAVER_PANEL_KEY，请由主窗服务启动面板。")
            return
        }

        let cleanURL = rawURL.hasSuffix("/") ? String(rawURL.dropLast()) : rawURL
        guard let parsed = URL(string: cleanURL),
              let scheme = parsed.scheme?.lowercased(),
              scheme == "http",
              let host = parsed.host?.lowercased(),
              ["127.0.0.1", "localhost", "::1"].contains(host)
        else {
            self.baseURL = nil
            self.configError = .nonLoopbackURL("面板仅允许连接本机回环 HTTP 服务（127.0.0.1），当前地址不可用。")
            return
        }

        self.baseURL = parsed
        self.configError = nil
    }

    func fetchStatus() async throws -> OCPanelStatus {
        try await send(method: "GET", path: "/panel/status", body: nil)
    }

    func confirm(scope: ScopeDraft) async throws -> OCPanelStatus {
        let payload = try OCScopeCodec.encodePayload(scope)
        return try await send(method: "POST", path: "/panel/confirm", body: payload)
    }

    func turnOff() async throws -> OCPanelStatus {
        try await send(method: "POST", path: "/panel/off", body: Data("{}".utf8))
    }

    func closeRun() async throws -> OCPanelStatus {
        try await send(method: "POST", path: "/panel/exit", body: Data("{}".utf8))
    }

    func pauseBudget() async throws -> OCPanelStatus {
        try await send(method: "POST", path: "/panel/pause", body: Data("{}".utf8))
    }

    func resumeBudget() async throws -> OCPanelStatus {
        try await send(method: "POST", path: "/panel/resume", body: Data("{}".utf8))
    }

    private func send(method: String, path: String, body: Data?) async throws -> OCPanelStatus {
        if let err = configError { throw err }
        guard let root = baseURL,
              let url = URL(string: path, relativeTo: root)?.absoluteURL
        else {
            throw OCPanelError.missingConfig("无效的面板服务地址。")
        }

        var req = URLRequest(url: url)
        req.httpMethod = method
        req.setValue(panelKey, forHTTPHeaderField: "X-Panel-Key")
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        if let body {
            req.httpBody = body
            req.setValue("application/json; charset=utf-8", forHTTPHeaderField: "Content-Type")
        }

        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await session.data(for: req)
        } catch {
            throw OCPanelError.transport("无法连接本机面板服务：\(error.localizedDescription)")
        }

        guard let http = response as? HTTPURLResponse else {
            throw OCPanelError.invalidResponse("收到非 HTTP 响应。")
        }

        guard (200...299).contains(http.statusCode) else {
            if let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
               let msg = OCScopeCodec.flexString(obj["error"]),
               !msg.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                throw OCPanelError.server(http.statusCode, msg)
            }
            let snippet = String(data: data, encoding: .utf8)?
                .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            let fallback = snippet.isEmpty
                ? "服务返回错误（HTTP \(http.statusCode)）。"
                : "服务返回错误（HTTP \(http.statusCode)）：\(snippet)"
            throw OCPanelError.server(http.statusCode, fallback)
        }

        return try Self.parseStatus(from: data)
    }

    static func parseStatus(from data: Data) throws -> OCPanelStatus {
        guard let rawText = String(data: data, encoding: .utf8) else {
            throw OCPanelError.invalidResponse("状态响应不是有效的 UTF-8 文本。")
        }
        guard let root = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
            throw OCPanelError.invalidResponse("状态响应不是有效的 JSON 对象。")
        }

        var status = OCPanelStatus()
        status.enabled = OCScopeCodec.flexBool(root["enabled"]) ?? false
        status.grant = OCScopeCodec.flexString(root["grant"]) ?? ""
        status.pending = OCScopeCodec.flexInt(root["pending"]) ?? 0
        status.inflight = OCScopeCodec.flexInt(root["inflight"]) ?? 0
        status.tickets = OCScopeCodec.flexInt(root["tickets"]) ?? 0

        if let budgetDict = root["budget"] as? [String: Any], !budgetDict.isEmpty {
            status.budget = OCBudgetStatus(
                count: OCScopeCodec.flexInt(budgetDict["count"]) ?? 0,
                failures: OCScopeCodec.flexInt(budgetDict["failures"]) ?? 0,
                pending: OCScopeCodec.flexInt(budgetDict["pending"]) ?? 0,
                paused: OCScopeCodec.flexBool(budgetDict["paused"]) ?? false,
                stopped: OCScopeCodec.flexBool(budgetDict["stopped"]) ?? false,
                reason: OCScopeCodec.flexString(budgetDict["reason"]) ?? "",
                warning: OCScopeCodec.flexString(budgetDict["warning"]) ?? "",
                leadName: OCScopeCodec.flexString(budgetDict["leadName"]) ?? "",
                workerName: OCScopeCodec.flexString(budgetDict["workerName"]) ?? "",
                modeLabel: OCScopeCodec.flexString(budgetDict["modeLabel"]) ?? "",
                notice: OCScopeCodec.flexString(budgetDict["notice"]) ?? ""
            )
        } else {
            status.budget = nil
        }

        if let scopeDict = root["scope"] as? [String: Any], !scopeDict.isEmpty {
            status.hasScope = true
            status.scope = OCScopeCodec.decode(from: scopeDict)
        } else {
            status.hasScope = false
            status.scope = OCScopeCodec.defaultScope
        }

        if let rawJobs = root["jobs"] as? [[String: Any]] {
            status.jobs = rawJobs.enumerated().map { idx, item in
                let rawID = OCScopeCodec.flexString(item["id"]) ?? ""
                let plan = OCScopeCodec.flexString(item["plan"]) ?? ""
                let sid = OCScopeCodec.flexString(item["sid"]) ?? ""
                let turn = OCScopeCodec.flexString(item["turn"]) ?? ""
                let phase = OCScopeCodec.flexString(item["phase"]) ?? ""
                let receipt = OCScopeCodec.flexString(item["receipt"]) ?? ""
                let ids: [String]
                if let arr = item["ids"] as? [Any] {
                    ids = arr.compactMap { OCScopeCodec.flexString($0) }.filter { !$0.isEmpty }
                } else {
                    ids = []
                }
                return OCJobItem(
                    id: rawID.isEmpty ? "job-\(idx + 1)" : rawID,
                    plan: plan,
                    sid: sid,
                    turn: turn,
                    phase: phase,
                    receipt: receipt,
                    ids: ids
                )
            }
        }

        status.rawJSON = singleLineJSON(rawText)
        return status
    }

    /// Preserves original JSON byte order/keys verbatim on a single line.
    static func singleLineJSON(_ text: String) -> String {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmed.contains("\n") && !trimmed.contains("\r") {
            return trimmed
        }
        var out = String()
        out.reserveCapacity(trimmed.count)
        var inString = false
        var escaped = false
        for ch in trimmed {
            if inString {
                out.append(ch)
                if escaped {
                    escaped = false
                } else if ch == "\\" {
                    escaped = true
                } else if ch == "\"" {
                    inString = false
                }
            } else {
                if ch == "\"" {
                    inString = true
                    out.append(ch)
                } else if ch == "\n" || ch == "\r" {
                    continue
                } else {
                    out.append(ch)
                }
            }
        }
        return out
    }
}

// MARK: - Shared Panel Store (used by both UI and OC_PANEL_ACTION self-test)

@MainActor
final class OCPanelModel: ObservableObject {
    @Published var status = OCPanelStatus()
    @Published var draft: ScopeDraft = OCScopeCodec.defaultScope
    @Published var appliedScope: ScopeDraft = OCScopeCodec.defaultScope
    @Published var editingScope: Bool = true
    @Published var busy: Bool = false
    @Published var refreshing: Bool = false
    @Published var connected: Bool = false
    @Published var error: String = ""
    @Published var notice: String = ""
    @Published var lastUpdated: Date?
    @Published var selectedSid: String = ""

    let client: OCPanelHTTPClient
    var onStatusChange: ((OCPanelStatus) -> Void)?
    var onRequestCollapse: (() -> Void)?

    private var hasInitializedView = false
    private var hasUserToggledView = false
    private var pollTask: Task<Void, Never>?
    private var isCollapsed = false
    private var mutationEpoch: UInt64 = 0

    init(client: OCPanelHTTPClient = OCPanelHTTPClient()) {
        self.client = client
    }

    var distinctSids: [String] {
        var seen = Set<String>()
        var list: [String] = []
        for job in status.jobs where !job.sid.isEmpty {
            if seen.insert(job.sid).inserted {
                list.append(job.sid)
            }
        }
        return list
    }

    var filteredJobs: [OCJobItem] {
        guard !selectedSid.isEmpty else { return status.jobs }
        return status.jobs.filter { $0.sid == selectedSid }
    }

    func startPolling() {
        stopPolling()
        pollTask = Task { [weak self] in
            guard let self else { return }
            await self.refresh(silent: false)
            while !Task.isCancelled {
                let interval: UInt64 = self.isCollapsed ? 10_000_000_000 : 3_000_000_000
                try? await Task.sleep(nanoseconds: interval)
                if Task.isCancelled { break }
                if !self.busy && !self.refreshing {
                    await self.refresh(silent: true)
                }
            }
        }
    }

    func stopPolling() {
        pollTask?.cancel()
        pollTask = nil
    }

    func setCollapsed(_ collapsed: Bool) {
        isCollapsed = collapsed
        if !collapsed {
            Task { await self.refresh(silent: true) }
        }
    }

    func openScopeEditor() {
        if status.enabled { notice = "要调整分工，请先撤权。已发送的工单仍保留在本机。"; return }
        hasUserToggledView = true
        draft = status.hasScope ? appliedScope : draft
        editingScope = true
        error = ""
    }

    func closeScopeEditor() {
        hasUserToggledView = true
        draft = appliedScope
        editingScope = false
        error = ""
    }

    @discardableResult
    func refresh(silent: Bool = false) async -> Bool {
        if refreshing { return false }
        refreshing = true
        let startEpoch = mutationEpoch
        if !silent { error = "" }
        defer { refreshing = false }
        do {
            let latest = try await client.fetchStatus()
            guard startEpoch == mutationEpoch else { return false }
            apply(latest, syncDraft: !editingScope || !hasInitializedView)
            if !hasInitializedView {
                hasInitializedView = true
                if !hasUserToggledView {
                    editingScope = !(latest.enabled || !latest.jobs.isEmpty)
                }
            }
            return true
        } catch {
            guard startEpoch == mutationEpoch else { return false }
            connected = false
            self.error = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func confirm() async -> Bool {
        guard !busy else { return false }
        busy = true
        mutationEpoch &+= 1
        error = ""
        notice = ""
        defer { busy = false }
        let normalized = OCScopeCodec.normalize(draft)
        draft = normalized
        do {
            let latest = try await client.confirm(scope: normalized)
            apply(latest, syncDraft: true)
            hasInitializedView = true
            hasUserToggledView = true
            editingScope = false
            notice = "已确认启用。可点「收起」在 OpenCode 原聊天继续，本面板不代发消息。"
            return true
        } catch {
            self.error = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func revoke() async -> Bool {
        guard !busy else { return false }
        busy = true
        mutationEpoch &+= 1
        error = ""
        notice = ""
        defer { busy = false }
        do {
            let latest = try await client.turnOff()
            apply(latest, syncDraft: !editingScope)
            hasInitializedView = true
            hasUserToggledView = true
            editingScope = false
            notice = "已撤销许可。新派单已拦截，已有同库单号与待核记录保留在本机。"
            return true
        } catch {
            self.error = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func pause() async -> Bool {
        guard !busy else { return false }
        busy = true
        mutationEpoch &+= 1
        error = ""
        notice = ""
        defer { busy = false }
        do {
            let latest = try await client.pauseBudget()
            apply(latest, syncDraft: !editingScope)
            hasInitializedView = true
            if latest.budget?.stopped == true {
                notice = "当前预算已处于停止状态。"
            } else if latest.budget?.paused == false {
                notice = "已提交暂停请求，当前服务端状态未显示暂停。"
            } else {
                notice = "已暂停工坊派单。恢复前不发新请求，原授权状态保持不变。"
            }
            return true
        } catch {
            self.error = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func resume() async -> Bool {
        guard !busy else { return false }
        busy = true
        mutationEpoch &+= 1
        error = ""
        notice = ""
        defer { busy = false }
        do {
            let latest = try await client.resumeBudget()
            apply(latest, syncDraft: !editingScope)
            hasInitializedView = true
            if latest.budget?.stopped == true {
                notice = "服务端仍处于停止状态，未恢复新派单。"
            } else if latest.budget?.paused == true {
                notice = "服务端仍处于暂停状态，未恢复新派单。"
            } else {
                notice = "已恢复工坊派单。仅在当前授权范围内继续执行。"
            }
            return true
        } catch {
            self.error = error.localizedDescription
            return false
        }
    }

    /// Headless self-test path invoked when OC_PANEL_ACTION=confirm|status|off|pause|resume.
    /// Runs the exact same model HTTP code once without creating UI or extra requests.
    func runActionOnce(_ action: OCPanelAction, env: [String: String] = ProcessInfo.processInfo.environment) async -> Int32 {
        if action == .confirm, let rawScope = env["OC_PANEL_SCOPE"]?.trimmingCharacters(in: .whitespacesAndNewlines), !rawScope.isEmpty {
            guard let scopeData = rawScope.data(using: .utf8),
                  let dict = (try? JSONSerialization.jsonObject(with: scopeData)) as? [String: Any]
            else {
                Self.writeStderr("OC_PANEL_SCOPE 不是合法 JSON 对象。\n")
                return 2
            }
            draft = OCScopeCodec.decode(from: dict, base: OCScopeCodec.defaultScope)
        }

        let ok: Bool
        switch action {
        case .status:
            ok = await refresh(silent: false)
        case .confirm:
            ok = await confirm()
        case .off:
            ok = await revoke()
        case .pause:
            ok = await pause()
        case .resume:
            ok = await resume()
        case .closeRun:
            do {
                let result = try await client.closeRun()
                Self.writeStdout(result.rawJSON + "\n")
                return 0
            } catch { return 1 }
        }

        if ok {
            Self.writeStdout(status.rawJSON + "\n")
            return 0
        } else {
            let msg = error.isEmpty ? "面板操作失败。" : error
            Self.writeStderr(msg + "\n")
            return 1
        }
    }

    private func apply(_ latest: OCPanelStatus, syncDraft: Bool) {
        status = latest
        connected = true
        lastUpdated = Date()
        error = ""
        if latest.hasScope {
            appliedScope = latest.scope
            if syncDraft {
                draft = latest.scope
            }
        } else if syncDraft {
            appliedScope = OCScopeCodec.defaultScope
            draft = OCScopeCodec.defaultScope
        }
        if !selectedSid.isEmpty && !distinctSids.contains(selectedSid) {
            selectedSid = ""
        }
        onStatusChange?(latest)
    }

    static func writeStdout(_ text: String) {
        if let data = text.data(using: .utf8) {
            FileHandle.standardOutput.write(data)
        }
    }

    static func writeStderr(_ text: String) {
        if let data = text.data(using: .utf8) {
            FileHandle.standardError.write(data)
        }
    }
}

// MARK: - SwiftUI Views

private struct OCCard<Content: View>: View {
    @ViewBuilder let content: Content

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            content
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(14)
        .background(.white, in: RoundedRectangle(cornerRadius: 13, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 13, style: .continuous)
                .stroke(OCPalette.hairline, lineWidth: 1)
        )
    }
}

private struct OCTag: View {
    let label: String
    var color: Color = OCPalette.forest
    var singleLine: Bool = false

    var body: some View {
        Text(label)
            .font(.system(size: 11, weight: .semibold))
            .lineLimit(singleLine ? 1 : nil)
            .truncationMode(.tail)
            .padding(.horizontal, 8.5)
            .padding(.vertical, 3.5)
            .foregroundStyle(color)
            .background(color.opacity(0.10), in: Capsule())
    }
}

private struct OCActionButton: View {
    let title: String
    let icon: String
    var color: Color = OCPalette.ink
    var primary: Bool = false
    var disabled: Bool = false
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Label(title, systemImage: icon)
                .font(.system(size: 12, weight: .semibold))
                .padding(.horizontal, 10)
                .padding(.vertical, 6)
                .foregroundStyle(primary ? Color.white : color)
                .background(
                    primary ? OCPalette.forest : Color.white,
                    in: RoundedRectangle(cornerRadius: 8, style: .continuous)
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .stroke(primary ? OCPalette.forest : OCPalette.ink.opacity(0.14), lineWidth: 1)
                )
        }
        .buttonStyle(.plain)
        .disabled(disabled)
        .opacity(disabled ? 0.45 : 1)
    }
}

private struct OCPanelView: View {
    @ObservedObject var model: OCPanelModel

    private static let timeFormatter: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "HH:mm:ss"
        return f
    }()

    var body: some View {
        VStack(spacing: 0) {
            topBar
            Divider()

            if !model.error.isEmpty {
                banner(text: model.error, tint: OCPalette.rust, icon: "exclamationmark.triangle.fill") {
                    model.error = ""
                }
            } else if !model.notice.isEmpty {
                banner(text: model.notice, tint: OCPalette.forest, icon: "checkmark.circle.fill") {
                    model.notice = ""
                }
            }

            if model.editingScope {
                setupView
            } else {
                dashboardView
            }
        }
        .foregroundStyle(OCPalette.ink)
        .background(OCPalette.parchment)
        .frame(minWidth: 780, minHeight: 560)
        .tint(OCPalette.forest)
        .overlay {
            if model.busy {
                VStack(spacing: 10) {
                    ProgressView("正在同步本机服务…")
                        .font(.system(size: 13, weight: .medium))
                }
                .padding(18)
                .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 13, style: .continuous))
            }
        }
    }

    // MARK: - Top Bar

    private var topBar: some View {
        HStack(spacing: 10) {
            ZStack {
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .fill(OCPalette.forest.opacity(0.12))
                    .frame(width: 34, height: 34)
                Image(systemName: "slider.horizontal.2.square.on.square")
                    .font(.system(size: 16, weight: .semibold))
                    .foregroundStyle(OCPalette.forest)
            }

            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 7) {
                    Text("河狸工坊")
                        .font(.system(size: 17, weight: .bold))
                        .fixedSize()
                    OCTag(
                        label: model.status.enabled ? "分工已启用" : "未启用",
                        color: model.status.enabled ? OCPalette.forest : OCPalette.rust,
                        singleLine: true
                    )
                    .fixedSize()
                    if let budget = model.status.budget {
                        OCTag(
                            label: budget.trimmedModeLabel.isEmpty ? "预算模式" : budget.trimmedModeLabel,
                            color: OCPalette.amber,
                            singleLine: true
                        )
                        if budget.stopped {
                            OCTag(label: "已停", color: OCPalette.rust, singleLine: true)
                                .fixedSize()
                        } else if budget.paused {
                            OCTag(label: "已暂停", color: OCPalette.amber, singleLine: true)
                                .fixedSize()
                        }
                    } else {
                        OCTag(label: "0元 · 本机模拟", color: OCPalette.amber, singleLine: true)
                            .fixedSize()
                    }
                }
                Text("在 OpenCode 原聊天提需求，在这里查看工单")
                    .font(.system(size: 11))
                    .foregroundStyle(OCPalette.subInk)
            }

            Spacer(minLength: 8)

            OCActionButton(
                title: model.refreshing ? "刷新中" : "刷新",
                icon: "arrow.clockwise",
                disabled: model.busy || model.refreshing
            ) {
                Task { await model.refresh(silent: false) }
            }
            .keyboardShortcut("r", modifiers: .command)

            if model.editingScope {
                OCActionButton(title: "查看状态", icon: "list.bullet.rectangle", disabled: model.busy) {
                    model.closeScopeEditor()
                }
            } else {
                OCActionButton(
                    title: model.status.enabled ? "调整说明" : "确认启用",
                    icon: "slider.horizontal.3",
                    primary: !model.status.enabled,
                    disabled: model.busy
                ) {
                    model.openScopeEditor()
                }
            }

            if model.status.enabled {
                OCActionButton(title: "撤权", icon: "xmark.shield", color: OCPalette.rust, disabled: model.busy) {
                    Task { await model.revoke() }
                }
            }

            OCActionButton(title: "收起", icon: "arrow.down.right.and.arrow.up.left") {
                model.onRequestCollapse?()
            }
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 10)
        .background(Color.white)
    }

    private func banner(text: String, tint: Color, icon: String, onDismiss: @escaping () -> Void) -> some View {
        HStack(spacing: 8) {
            Image(systemName: icon)
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(tint)
            Text(text)
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(tint)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 6)
            Button {
                onDismiss()
            } label: {
                Image(systemName: "xmark")
                    .font(.system(size: 10, weight: .bold))
                    .foregroundStyle(tint.opacity(0.8))
            }
            .buttonStyle(.plain)
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 7.5)
        .background(tint.opacity(0.11))
    }

    // MARK: - Setup / Scope Configuration View

    private var setupView: some View {
        HStack(spacing: 0) {
            ScrollView(.vertical, showsIndicators: false) {
                VStack(alignment: .leading, spacing: 14) {
                    OCTag(label: model.status.enabled ? "分工更新 · 确认前原授权有效" : "首次核对 · 尚未启用", color: OCPalette.forest)

                    Text("在 OpenCode 继续聊")
                        .font(.system(size: 22, weight: .bold))
                        .lineSpacing(4)

                    Text("确认后收起面板，回到 OpenCode。两个项目共用分工，各自保留材料和回执。")
                        .font(.system(size: 12.5))
                        .foregroundStyle(OCPalette.subInk)
                        .lineSpacing(3.5)
                        .fixedSize(horizontal: false, vertical: true)

                    if let budget = model.status.budget {
                        budgetSummaryCard(budget)
                    }

                    identityDisclosureCard

                    if model.status.enabled || !model.status.jobs.isEmpty {
                        Button("保留原设置并返回查看") {
                            model.closeScopeEditor()
                        }
                        .buttonStyle(.link)
                        .font(.system(size: 12, weight: .semibold))
                    }
                }
                .padding(18)
            }
            .frame(width: 280)
            .frame(maxHeight: .infinity, alignment: .topLeading)

            Divider()

            ScopePicker(
                draft: $model.draft,
                worker: model.status.budget.map { $0.trimmedWorkerName } ?? "本机模拟执行（0元）",
                modeLabel: model.status.budget?.trimmedModeLabel ?? "模拟固定套餐 · 不计费",
                upgrading: model.status.enabled,
                onConfirm: {
                    Task { await model.confirm() }
                }
            )
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .padding(12)
            .background(Color.white)
            .disabled(model.busy)
        }
    }

    // MARK: - Dashboard / Status & Jobs View

    private var dashboardView: some View {
        HStack(alignment: .top, spacing: 0) {
            ScrollView(.vertical, showsIndicators: true) {
                VStack(alignment: .leading, spacing: 12) {
                    grantAndStatusCard
                    identityDisclosureCard
                    activeScopeCard
                    collapseNoticeCard
                }
                .padding(16)
            }
            .frame(width: 315)
            .frame(maxHeight: .infinity, alignment: .topLeading)

            Divider()

            jobsColumn
        }
    }

    private var identityDisclosureCard: some View {
        let budget = model.status.budget
        let leadText: String
        let workerText: String
        let costText: String
        if let budget {
            leadText = budget.trimmedLeadName.isEmpty ? "未标明" : budget.trimmedLeadName
            workerText = budget.trimmedWorkerName.isEmpty ? "未标明" : budget.trimmedWorkerName
            costText = budget.trimmedModeLabel.isEmpty ? "以服务模式为准" : budget.trimmedModeLabel
        } else {
            leadText = "OpenCode 本机模拟主导"
            workerText = "本机模拟执行"
            costText = "0元（仅本机隔离模拟）"
        }

        return OCCard {
            HStack {
                Text("本场角色与材料边界")
                    .font(.system(size: 13, weight: .bold))
                Spacer()
                if budget == nil {
                    OCTag(label: "0元", color: OCPalette.forest)
                }
            }

            VStack(alignment: .leading, spacing: 6.5) {
                infoRow(icon: "bubble.left.and.bubble.right.fill", label: "主导", value: leadText)
                infoRow(icon: "person.crop.circle.badge.checkmark", label: "执行", value: workerText)
                infoRow(icon: "yensign.circle.fill", label: "费用", value: costText)
                infoRow(icon: "number.square.fill", label: "允许", value: "允许两位编号文字整理")
                infoRow(icon: "lock.shield.fill", label: "保留", value: "在行首标注〔本机保留〕，该行不交接", highlight: true)
            }
        }
    }

    private func budgetSummaryCard(_ budget: OCBudgetStatus) -> some View {
        OCCard {
            HStack(spacing: 6) {
                Text("工坊预算")
                    .font(.system(size: 13, weight: .bold))
                Spacer(minLength: 4)
                budgetStateTag(budget)
            }
            budgetControlSection(budget, showTicketFooter: false)
        }
    }

    private var grantAndStatusCard: some View {
        OCCard {
            HStack(spacing: 6) {
                Text(model.status.budget == nil ? "授权状态" : "授权与预算")
                    .font(.system(size: 13, weight: .bold))
                Spacer(minLength: 4)
                if let budget = model.status.budget {
                    budgetStateTag(budget)
                }
                OCTag(
                    label: model.status.enabled ? "分工已确认" : "未启用 / 已撤权",
                    color: model.status.enabled ? OCPalette.forest : OCPalette.rust,
                    singleLine: true
                )
            }

            VStack(alignment: .leading, spacing: 4) {
                Text("当前授权摘要")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(OCPalette.subInk)
                Text(model.status.grant.isEmpty ? "无有效授权" : model.status.grant)
                    .font(.system(size: 12, design: .monospaced))
                    .foregroundStyle(model.status.grant.isEmpty ? OCPalette.subInk : OCPalette.ink)
                    .textSelection(.enabled)
                    .padding(.horizontal, 9)
                    .padding(.vertical, 6)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(OCPalette.parchment, in: RoundedRectangle(cornerRadius: 7, style: .continuous))
            }

            if let budget = model.status.budget {
                budgetControlSection(budget, showTicketFooter: true)
            } else {
                HStack(spacing: 8) {
                    metricPill(title: "进行中", value: model.status.inflight, tint: OCPalette.forest)
                    metricPill(title: "待核", value: model.status.pending, tint: OCPalette.amber)
                    metricPill(title: "票据", value: model.status.tickets, tint: OCPalette.ink)
                }
            }
        }
    }

    @ViewBuilder
    private func budgetControlSection(_ budget: OCBudgetStatus, showTicketFooter: Bool) -> some View {
        HStack(spacing: 6) {
            metricPill(
                title: "工坊请求",
                valueText: "\(budget.count)/\(OCBudgetStatus.requestLimit)",
                tint: budgetCountTint(budget)
            )
            metricPill(
                title: "连败",
                valueText: "\(budget.failures)",
                tint: budget.failures > 0 ? OCPalette.rust : OCPalette.ink
            )
            metricPill(
                title: "待核",
                valueText: "\(budget.pending)",
                tint: budget.pending > 0 ? OCPalette.amber : OCPalette.ink
            )
        }

        if showTicketFooter {
            let extraPending = model.status.pending != budget.pending ? " · 工单待核 \(model.status.pending)" : ""
            Text("进行中 \(model.status.inflight)\(extraPending) · 票据 \(model.status.tickets)")
                .font(.system(size: 11))
                .monospacedDigit()
                .foregroundStyle(OCPalette.subInk)
        }

        if budget.stopped || !budget.trimmedReason.isEmpty {
            let title = budget.stopped ? "已停原因" : (budget.paused ? "暂停原因" : "状态说明")
            let detail = budget.trimmedReason.isEmpty ? "已触发停止保护" : budget.trimmedReason
            budgetNoteRow(
                icon: budget.stopped ? "xmark.octagon.fill" : "pause.circle.fill",
                title: title,
                text: detail,
                tint: OCPalette.rust
            )
        }

        if !budget.trimmedWarning.isEmpty {
            budgetNoteRow(
                icon: "exclamationmark.triangle.fill",
                title: "容错警告",
                text: budget.trimmedWarning,
                tint: OCPalette.amber
            )
        }

        if !budget.trimmedNotice.isEmpty {
            budgetNoteRow(
                icon: "bell.fill",
                title: "本地通知",
                text: budget.trimmedNotice,
                tint: OCPalette.forest
            )
        }

        HStack(spacing: 8) {
            OCActionButton(
                title: "暂停",
                icon: "pause.circle",
                color: OCPalette.amber,
                disabled: model.busy || budget.paused || budget.stopped
            ) {
                Task { await model.pause() }
            }
            OCActionButton(
                title: "恢复",
                icon: "play.circle",
                color: OCPalette.forest,
                primary: budget.paused && !budget.stopped,
                disabled: model.busy || (!budget.paused || budget.stopped)
            ) {
                Task { await model.resume() }
            }
            Spacer(minLength: 0)
        }
    }

    private func budgetStateTag(_ budget: OCBudgetStatus) -> some View {
        let label: String
        let color: Color
        if budget.stopped {
            label = "已停"
            color = OCPalette.rust
        } else if budget.paused {
            label = "已暂停"
            color = OCPalette.amber
        } else {
            label = "预算正常"
            color = OCPalette.forest
        }
        return OCTag(label: label, color: color, singleLine: true)
    }

    private func budgetCountTint(_ budget: OCBudgetStatus) -> Color {
        if budget.stopped || budget.count >= OCBudgetStatus.requestLimit {
            return OCPalette.rust
        }
        if budget.paused || budget.count >= 21 {
            return OCPalette.amber
        }
        return OCPalette.forest
    }

    private func budgetNoteRow(icon: String, title: String, text: String, tint: Color) -> some View {
        HStack(alignment: .top, spacing: 6) {
            Image(systemName: icon)
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(tint)
                .padding(.top, 1.5)
            VStack(alignment: .leading, spacing: 1.5) {
                Text(title)
                    .font(.system(size: 10.5, weight: .bold))
                    .foregroundStyle(tint)
                Text(text)
                    .font(.system(size: 11.5))
                    .foregroundStyle(OCPalette.ink)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
            }
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 9)
        .padding(.vertical, 6.5)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(tint.opacity(0.09), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .stroke(tint.opacity(0.22), lineWidth: 1)
        )
    }

    private var activeScopeCard: some View {
        let info = OCScopeCodec.summary(model.status.scope, budget: model.status.budget)
        return OCCard {
            HStack {
                Text("旧工具模式与限额")
                    .font(.system(size: 13, weight: .bold))
                Spacer()
                Button(model.status.enabled ? "如何修改" : "去配置") {
                    model.openScopeEditor()
                }
                .buttonStyle(.link)
                .font(.system(size: 11.5, weight: .semibold))
            }

            if !model.status.hasScope {
                Text("尚未确认分工范围。点击上方「确认启用」核对旧工具模式与限额。")
                    .font(.system(size: 12))
                    .foregroundStyle(OCPalette.subInk)
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                OCTag(label: info.modeTitle, color: model.status.scope.other ? OCPalette.rust : OCPalette.forest)
                Text(info.detail)
                    .font(.system(size: 12))
                    .foregroundStyle(OCPalette.ink)
                    .lineSpacing(3)
                    .fixedSize(horizontal: false, vertical: true)
                Text(info.quota)
                    .font(.system(size: 11))
                    .foregroundStyle(OCPalette.subInk)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private var collapseNoticeCard: some View {
        OCCard {
            HStack(spacing: 6) {
                Image(systemName: "menubar.rectangle")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(OCPalette.forest)
                Text("收起与退出")
                    .font(.system(size: 12.5, weight: .bold))
            }

            Text("收起仅隐藏面板，不改变暂停或停发状态。从菜单栏「河狸」可重新展开。退出本场会停止新发，已发请求仍需核对。")
                .font(.system(size: 11.5))
                .foregroundStyle(OCPalette.subInk)
                .lineSpacing(3)
                .fixedSize(horizontal: false, vertical: true)

            HStack(spacing: 8) {
                OCActionButton(title: "收起小窗继续", icon: "arrow.down.right.and.arrow.up.left") {
                    model.onRequestCollapse?()
                }
                if model.status.budget != nil {
                    OCActionButton(title: "退出本场", icon: "power") { NSApp.terminate(nil) }
                } else if !model.status.enabled {
                    OCActionButton(title: "确认启用", icon: "checkmark.circle", primary: true, disabled: model.busy) {
                        model.openScopeEditor()
                    }
                }
            }
        }
    }

    private var jobsColumn: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .firstTextBaseline) {
                Text("同库工单")
                    .font(.system(size: 17, weight: .bold))
                Text("共 \(model.status.jobs.count) 条")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(OCPalette.subInk)
                Spacer()
                if let ts = model.lastUpdated {
                    Text("已刷新 \(Self.timeFormatter.string(from: ts))")
                        .font(.system(size: 11))
                        .monospacedDigit()
                        .foregroundStyle(OCPalette.subInk)
                } else {
                    Text(model.connected ? "已连接" : "待刷新")
                        .font(.system(size: 11))
                        .foregroundStyle(OCPalette.subInk)
                }
            }

            if model.distinctSids.count > 1 {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        sidFilterChip(title: "全部原窗 (\(model.status.jobs.count))", sid: "")
                        ForEach(model.distinctSids, id: \.self) { sid in
                            sidFilterChip(title: "原窗 \(shortID(sid))", sid: sid)
                        }
                    }
                }
            }

            ScrollView(.vertical, showsIndicators: true) {
                VStack(alignment: .leading, spacing: 10) {
                    if model.filteredJobs.isEmpty {
                        OCCard {
                            Text("同库暂无工单")
                                .font(.system(size: 13.5, weight: .bold))
                            Text(model.status.budget?.stopped == true ? "本场已停发，保留已有记录。" : model.status.budget?.paused == true ? "已暂停，恢复后才能发出新请求。" : model.status.enabled
                                 ? "当前分工已启用。请在 OpenCode 原聊天中正常提需求，这里会自动同步显示同库单号、原窗、回执与状态。"
                                 : "尚未启用协作许可。点击「确认启用」核对分工后，再回到 OpenCode 原聊天发消息。")
                                .font(.system(size: 12))
                                .foregroundStyle(OCPalette.subInk)
                                .lineSpacing(3.5)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    } else {
                        ForEach(model.filteredJobs) { job in
                            jobCard(job)
                        }
                    }
                }
                .padding(.bottom, 8)
            }
        }
        .padding(16)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(OCPalette.sidebarBg)
    }

    private func sidFilterChip(title: String, sid: String) -> some View {
        let active = model.selectedSid == sid
        return Button {
            model.selectedSid = sid
        } label: {
            Text(title)
                .font(.system(size: 11, weight: .semibold))
                .padding(.horizontal, 9)
                .padding(.vertical, 4)
                .foregroundStyle(active ? Color.white : OCPalette.ink)
                .background(active ? OCPalette.forest : Color.white, in: Capsule())
                .overlay(Capsule().stroke(OCPalette.hairline, lineWidth: 1))
        }
        .buttonStyle(.plain)
    }

    private func jobCard(_ job: OCJobItem) -> some View {
        OCCard {
            HStack(alignment: .center, spacing: 8) {
                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 6) {
                        Text("单号")
                            .font(.system(size: 10.5, weight: .semibold))
                            .foregroundStyle(OCPalette.subInk)
                        Text(job.id)
                            .font(.system(size: 12.5, weight: .bold, design: .monospaced))
                            .textSelection(.enabled)
                    }
                    if !job.plan.isEmpty {
                        Text("计划 \(job.plan)")
                            .font(.system(size: 11, design: .monospaced))
                            .foregroundStyle(OCPalette.subInk)
                            .textSelection(.enabled)
                    }
                }
                Spacer(minLength: 6)
                OCTag(
                    label: job.phase.isEmpty ? "状态待刷新" : job.phase,
                    color: phaseColor(job.phase)
                )
            }

            Divider()

            VStack(alignment: .leading, spacing: 5.5) {
                jobFieldRow(label: "原窗", value: job.sid.isEmpty ? "未标明" : job.sid, mono: true)
                jobFieldRow(label: "回合", value: job.turn.isEmpty ? "未标明" : job.turn, mono: true)
                jobFieldRow(
                    label: "编号",
                    value: job.ids.isEmpty ? "无获准编号" : job.ids.joined(separator: "  "),
                    mono: true
                )
                jobFieldRow(
                    label: "回执",
                    value: job.receipt.isEmpty ? "暂无回执" : job.receipt,
                    mono: !job.receipt.isEmpty
                )
            }
        }
    }

    private func jobFieldRow(label: String, value: String, mono: Bool) -> some View {
        HStack(alignment: .top, spacing: 8) {
            Text(label)
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(OCPalette.subInk)
                .frame(width: 34, alignment: .leading)
            Text(value)
                .font(mono ? .system(size: 11.5, design: .monospaced) : .system(size: 11.5))
                .foregroundStyle(OCPalette.ink)
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private func infoRow(icon: String, label: String, value: String, highlight: Bool = false) -> some View {
        HStack(alignment: .top, spacing: 7) {
            Image(systemName: icon)
                .font(.system(size: 11.5, weight: .semibold))
                .foregroundStyle(highlight ? OCPalette.rust : OCPalette.forest)
                .frame(width: 15, alignment: .center)
                .padding(.top, 1)
            Text(label)
                .font(.system(size: 11.5, weight: .semibold))
                .foregroundStyle(OCPalette.subInk)
                .frame(width: 30, alignment: .leading)
            Text(value)
                .font(.system(size: 11.5, weight: highlight ? .bold : .medium))
                .foregroundStyle(highlight ? OCPalette.rust : OCPalette.ink)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private func metricPill(title: String, value: Int, tint: Color) -> some View {
        metricPill(title: title, valueText: "\(value)", tint: tint)
    }

    private func metricPill(title: String, valueText: String, tint: Color) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title)
                .font(.system(size: 10.5, weight: .semibold))
                .foregroundStyle(OCPalette.subInk)
                .lineLimit(1)
            Text(valueText)
                .font(.system(size: 19, weight: .bold, design: .rounded))
                .monospacedDigit()
                .foregroundStyle(tint)
                .lineLimit(1)
                .minimumScaleFactor(0.75)
        }
        .padding(.horizontal, 9)
        .padding(.vertical, 7)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(OCPalette.parchment, in: RoundedRectangle(cornerRadius: 8.5, style: .continuous))
    }

    private func phaseColor(_ phase: String) -> Color {
        if phase.contains("验") || phase.contains("完") || phase.contains("收") {
            return OCPalette.forest
        }
        if phase.contains("待") || phase.contains("停") || phase.contains("撤") || phase.contains("核") || phase.contains("失") {
            return OCPalette.rust
        }
        return OCPalette.amber
    }

    private func shortID(_ value: String) -> String {
        guard value.count > 14 else { return value }
        return String(value.prefix(6)) + "…" + String(value.suffix(5))
    }
}

// MARK: - AppKit Delegate (Window + Status Item Collapse)

@MainActor
final class OCPanelAppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate {
    private let model = OCPanelModel()
    private var window: NSWindow!
    private var statusItem: NSStatusItem?
    private var statusMenuItem: NSMenuItem?
    private var pauseMenuItem: NSMenuItem?
    private var resumeMenuItem: NSMenuItem?
    private var revokeMenuItem: NSMenuItem?
    private var signalSources: [DispatchSourceSignal] = []

    func applicationDidFinishLaunching(_ notification: Notification) {
        installSignalHandlers()
        installAppMenu()
        installStatusItem()

        let win = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 880, height: 680),
            styleMask: [.titled, .closable, .resizable, .miniaturizable],
            backing: .buffered,
            defer: false
        )
        win.title = "河狸工坊 · OpenCode 面板"
        win.minSize = NSSize(width: 780, height: 560)
        win.isReleasedWhenClosed = false
        win.delegate = self
        win.contentView = NSHostingView(rootView: OCPanelView(model: model))
        win.center()
        self.window = win

        model.onStatusChange = { [weak self] st in
            self?.updateStatusItem(st)
        }
        model.onRequestCollapse = { [weak self] in
            self?.collapseWindow()
        }

        win.orderFront(nil)
        model.startPolling()
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard ProcessInfo.processInfo.environment["OC_ISOLATED_CANDIDATE"] == "1" else { return .terminateNow }
        model.stopPolling()
        Task { @MainActor in
            do {
                _ = try await model.client.closeRun()
                sender.reply(toApplicationShouldTerminate: true)
            } catch {
                model.error = "未能确认停发，请核对本场状态。"
                sender.reply(toApplicationShouldTerminate: false)
            }
        }
        return .terminateLater
    }

    func applicationWillTerminate(_ notification: Notification) {
        model.stopPolling()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        false
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if !flag {
            expandWindow()
        }
        return true
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        collapseWindow()
        return false
    }

    private func installAppMenu() {
        let menu = NSMenu()
        let appItem = NSMenuItem()
        menu.addItem(appItem)
        let sub = NSMenu()
        let openItem = sub.addItem(withTitle: "展开面板", action: #selector(expandWindow), keyEquivalent: "o")
        openItem.target = self
        let hideItem = sub.addItem(withTitle: "收起面板（后台继续）", action: #selector(collapseWindow), keyEquivalent: "w")
        hideItem.target = self
        let refreshItem = sub.addItem(withTitle: "刷新状态", action: #selector(refreshNow), keyEquivalent: "r")
        refreshItem.target = self
        sub.addItem(.separator())
        sub.addItem(withTitle: "退出河狸工坊面板", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = sub
        NSApp.mainMenu = menu
    }

    private func installStatusItem() {
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        if let button = item.button {
            button.image = NSImage(systemSymbolName: "slider.horizontal.2.square.on.square", accessibilityDescription: "河狸工坊")
            button.imagePosition = .imageLeading
            button.title = " 河狸"
        }

        let menu = NSMenu()
        let stateLine = NSMenuItem(title: "状态：待刷新", action: nil, keyEquivalent: "")
        stateLine.isEnabled = false
        menu.addItem(stateLine)
        menu.addItem(.separator())

        let showItem = NSMenuItem(title: "展开面板", action: #selector(expandWindow), keyEquivalent: "")
        showItem.target = self
        menu.addItem(showItem)

        let refreshItem = NSMenuItem(title: "立即刷新", action: #selector(refreshNow), keyEquivalent: "")
        refreshItem.target = self
        menu.addItem(refreshItem)

        let pauseItem = NSMenuItem(title: "暂停工坊", action: #selector(pauseNow), keyEquivalent: "")
        pauseItem.target = self
        pauseItem.isHidden = true
        pauseItem.isEnabled = false
        menu.addItem(pauseItem)

        let resumeItem = NSMenuItem(title: "恢复工坊", action: #selector(resumeNow), keyEquivalent: "")
        resumeItem.target = self
        resumeItem.isHidden = true
        resumeItem.isEnabled = false
        menu.addItem(resumeItem)

        let revokeItem = NSMenuItem(title: "撤权", action: #selector(revokeNow), keyEquivalent: "")
        revokeItem.target = self
        revokeItem.isEnabled = false
        menu.addItem(revokeItem)

        menu.addItem(.separator())
        menu.addItem(withTitle: "退出面板", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")

        item.menu = menu
        self.statusItem = item
        self.statusMenuItem = stateLine
        self.pauseMenuItem = pauseItem
        self.resumeMenuItem = resumeItem
        self.revokeMenuItem = revokeItem
    }

    private func updateStatusItem(_ st: OCPanelStatus) {
        if let budget = st.budget {
            let stateText = budget.stopped ? "已停" : (budget.paused ? "已暂停" : (st.enabled ? "已启用" : "未启用"))
            statusMenuItem?.title = "状态：\(stateText) · 请求 \(budget.count)/\(OCBudgetStatus.requestLimit) · 工单 \(st.jobs.count)"
            pauseMenuItem?.isHidden = false
            pauseMenuItem?.isEnabled = !budget.paused && !budget.stopped
            resumeMenuItem?.isHidden = false
            resumeMenuItem?.isEnabled = budget.paused && !budget.stopped
        } else {
            let summary = st.enabled
                ? "状态：已启用 · 工单 \(st.jobs.count) · 进行中 \(st.inflight)"
                : "状态：未启用 · 工单 \(st.jobs.count)"
            statusMenuItem?.title = summary
            pauseMenuItem?.isHidden = true
            pauseMenuItem?.isEnabled = false
            resumeMenuItem?.isHidden = true
            resumeMenuItem?.isEnabled = false
        }
        revokeMenuItem?.isEnabled = st.enabled && !model.busy
        if let button = statusItem?.button {
            if let budget = st.budget, budget.stopped {
                button.title = " 河狸·已停"
            } else if let budget = st.budget, budget.paused {
                button.title = " 河狸·暂停"
            } else if st.enabled && (st.inflight > 0 || st.pending > 0) {
                button.title = " 河狸(\(st.inflight + st.pending))"
            } else {
                button.title = st.enabled ? " 河狸" : " 河狸·停"
            }
        }
    }

    @objc private func expandWindow() {
        model.setCollapsed(false)
        window.deminiaturize(nil)
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    @objc private func collapseWindow() {
        model.setCollapsed(true)
        window.orderOut(nil)
    }

    @objc private func refreshNow() {
        Task { await model.refresh(silent: false) }
    }

    @objc private func pauseNow() {
        Task { await model.pause() }
    }

    @objc private func resumeNow() {
        Task { await model.resume() }
    }

    @objc private func revokeNow() {
        Task { await model.revoke() }
    }

    private func installSignalHandlers() {
        for sig in [SIGINT, SIGTERM] {
            signal(sig, SIG_IGN)
            let source = DispatchSource.makeSignalSource(signal: sig, queue: .main)
            source.setEventHandler {
                NSApp.terminate(nil)
            }
            source.resume()
            signalSources.append(source)
        }
    }
}

// MARK: - Library-Mode Entry Point (swiftc -parse-as-library)

@main
enum OCPanelMain {
    @MainActor private static var retainedDelegate: OCPanelAppDelegate?

    @MainActor
    static func main() {
        if let output = ProcessInfo.processInfo.environment["OC_PANEL_PREVIEW"] {
            let app = NSApplication.shared
            app.setActivationPolicy(.accessory)
            app.appearance = NSAppearance(named: .aqua)
            let model = OCPanelModel()
            Task { @MainActor in
                guard await model.refresh(silent: false) else { OCPanelModel.writeStderr(model.error); exit(2) }
                let view = NSHostingView(rootView: OCPanelView(model:model))
                let win = NSWindow(contentRect: NSRect(x:0,y:0,width:940,height:714), styleMask:[.borderless], backing:.buffered, defer:false)
                win.contentView=view
                view.frame = NSRect(x:0,y:0,width:940,height:714)
                view.layoutSubtreeIfNeeded()
                try? await Task.sleep(nanoseconds: 300_000_000)
                guard let bitmap=view.bitmapImageRepForCachingDisplay(in:view.bounds) else { exit(3) }
                view.cacheDisplay(in:view.bounds,to:bitmap)
                guard let data=bitmap.representation(using:.png,properties:[:]) else { exit(4) }
                do { try data.write(to:URL(fileURLWithPath:output)) } catch { exit(5) }
                OCPanelModel.writeStdout(model.status.rawJSON+"\n"); exit(0)
            }
            app.run(); return
        }
        switch OCPanelAction.parseEnvironment() {
        case .valid(let action):
            let model = OCPanelModel()
            Task { @MainActor in
                let code = await model.runActionOnce(action)
                fflush(stdout)
                fflush(stderr)
                exit(code)
            }
            RunLoop.main.run()
            return

        case .invalid(let raw):
            OCPanelModel.writeStderr("未知的 OC_PANEL_ACTION：\(raw)（仅支持 confirm / status / off / pause / resume）。\n")
            exit(2)

        case .none:
            let app = NSApplication.shared
            app.setActivationPolicy(.regular)
            app.appearance = NSAppearance(named: .aqua)
            let delegate = OCPanelAppDelegate()
            retainedDelegate = delegate
            app.delegate = delegate
            withExtendedLifetime(delegate) {
                app.run()
            }
        }
    }
}
