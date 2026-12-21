import AppKit
import Security
import Darwin
import CryptoKit

// Only a registered copy may enter the existing workshop. No business data is written here.
struct WorkshopInstall {
    static let identifier = "org.legionopen.beaver.workshop"
    static let build = 2026122118
    static let title = "河狸工坊.app"
    static let ids = [identifier, "org.legionopen.desktop", "org.legionopen.beaver"]
    private static let fm = FileManager.default
    struct Stop: LocalizedError {
        let message: String
        init(_ message: String) { self.message = message }
        var errorDescription: String? { message }
    }
    struct Copy: Equatable, Codable {
        let path: String, identifier: String, signature: String
        let build: Int, device: Int32, inode: UInt64
        var url: URL { URL(fileURLWithPath: path, isDirectory: true) }
        let version: String
        let portable: Bool
        var label: String { "\(version)（\(build)）\n\(path)" }
        func sameFile(_ other: Copy) -> Bool { device == other.device && inode == other.inode }
    }
    struct Inventory {
        var copies: [Copy] = []
        var warnings: [String] = []
        var canInstall: Bool { copies.isEmpty && warnings.isEmpty }
    }

    let source: Copy
    let support: URL
    let applications: [URL]
    var state: URL { support.appendingPathComponent(Self.identifier + ".install") }
    var receipt: URL { state.appendingPathComponent("installation.json") }
    var dataRoot: URL { support.appendingPathComponent("河狸工坊") }
    init(source: URL, support: URL, applications: [URL]) throws {
        self.support = support
        self.applications = applications
        self.source = try Self.inspect(source)
        guard self.source.build == Self.build else { throw Stop("请使用 0.1.18 的完整安装包。") }
        try checkLocation(source, installing: false)
        for name in ["工坊数据", "受管安装", "日记运行", "日记数据"] {
            try Self.directory(dataRoot.appendingPathComponent(name), mayBeMissing: true)
        }
    }

    // lstat catches dangling links too. Never resolve a supplied link and update its target.
    static func item(_ url: URL) throws -> stat? {
        var s = stat()
        if lstat(url.path, &s) == 0 { return s }
        if errno == ENOENT { return nil }
        throw Stop("无法核对路径，请检查权限或磁盘。\n\(url.path)")
    }
    static func directory(_ url: URL, mayBeMissing: Bool = false) throws {
        guard url.isFileURL, url.path.hasPrefix("/"), !url.pathComponents.contains("..") else {
            throw Stop("请使用完整的本机路径。")
        }
        var part = URL(fileURLWithPath: "/", isDirectory: true)
        for component in url.pathComponents.dropFirst() {
            part.appendPathComponent(component, isDirectory: true)
            guard let s = try item(part) else {
                if mayBeMissing { return }
                throw Stop("目录已移动或磁盘不在线。\n\(part.path)")
            }
            guard s.st_mode & S_IFMT == S_IFDIR else { throw Stop("请使用没有链接的真实目录。\n\(part.path)") }
        }
    }
    private static func regular(_ url: URL, limit: Int64 = Int64.max) throws {
        guard let s = try item(url), s.st_mode & S_IFMT == S_IFREG, s.st_nlink == 1, s.st_size <= limit else {
            throw Stop("文件缺失、有链接或大小异常。\n\(url.path)")
        }
    }
    private static func plist(_ url: URL) throws -> [String: Any] {
        try regular(url, limit: 4_194_304)
        return try PropertyListSerialization.propertyList(from: Data(contentsOf: url), format: nil) as? [String: Any] ?? [:]
    }
    static func inspect(_ url: URL, matching: String? = nil, staged: Bool = false) throws -> Copy {
        guard (staged || url.pathExtension.lowercased() == "app"),
              !url.deletingLastPathComponent().pathComponents.contains(where: { $0.lowercased().hasSuffix(".app") }) else {
            throw Stop("不能使用嵌套应用或非应用路径。\n\(url.path)")
        }
        try directory(url)
        let contents = url.appendingPathComponent("Contents")
        try directory(contents)
        let info = try plist(contents.appendingPathComponent("Info.plist"))
        guard let bundleID = info["CFBundleIdentifier"] as? String, ids.contains(bundleID),
              let short = info["CFBundleShortVersionString"] as? String,
              info["CFBundleName"] as? String == "河狸工坊", info["CFBundlePackageType"] as? String == "APPL",
              let executable = info["CFBundleExecutable"] as? String,
              let number = info["CFBundleVersion"] as? String, let version = Int(number), String(version) == number else {
            throw Stop("产品或通道不符，已保留原程序。\n\(url.path)")
        }
        guard version <= build else { throw Stop("已有更高版本（\(number)），不能降级。\n\(url.path)") }
        let legacy = short == "0.1.9" && version == 10 && bundleID == "org.legionopen.desktop" && executable == "河狸工坊"
        guard legacy || executable == "BeaverWorkshop" else { throw Stop("旧程序的名称或版本不符。") }
        let current = version == build && short == "0.1.18" && bundleID == identifier
        let published = version > 0 && version < build && (
            (short == "0.1.17" && bundleID == identifier && version == 2026122003) || short == "0.1.9")
        guard current || (published && !staged) else { throw Stop("无法核准原版本或应用标识，保留原件。\n"+url.path) }
        // No extra files, symlinks, hard links, or unsealed payloads inside the app.
        var failed = false
        guard let tree = fm.enumerator(at: url, includingPropertiesForKeys: [], errorHandler: { _,_ in failed = true; return false })
        else { throw Stop("无法读取程序包。\n\(url.path)") }
        var files = Set<String>()
        for case let entry as URL in tree {
            guard let s = try item(entry) else { throw Stop("检查期间程序有变化。") }
            if s.st_mode & S_IFMT == S_IFDIR { continue }
            guard s.st_mode & S_IFMT == S_IFREG, s.st_nlink == 1 else { throw Stop("程序包内有链接或特殊文件。\n\(entry.path)") }
            files.insert(String(entry.path.dropFirst(url.path.count + 1)))
        }
        let seal = try plist(contents.appendingPathComponent("_CodeSignature/CodeResources"))
        let needed = legacy ? ["core/workshop.py","core/legion.py","legion-open"] : published ? ["core/panel.py", "core/legion.py", "panel.html"] : ["core/panel.py", "core/trusted_install.py", "panel.html",
                      "原窗套件/源码/core/trusted_install.py", "runtime/bin/python3.12"]
        guard !failed, let sealed = seal["files2"] as? [String: Any],
              needed.allSatisfy({ sealed["Resources/" + $0] != nil }),
              files == Set(sealed.keys.map { "Contents/" + $0 }).union(["Contents/Info.plist",
                    "Contents/MacOS/" + executable, "Contents/_CodeSignature/CodeResources"]),
              (published ? ["MacOS/" + executable] : ["MacOS/BeaverWorkshop","Resources/runtime/bin/python3.12"])
                .allSatisfy({ fm.isExecutableFile(atPath: contents.appendingPathComponent($0).path) }) else {
            throw Stop("程序组件不全或有额外文件，已停止。\n\(url.path)")
        }
        if version == build {
            // An ad hoc signature alone cannot identify the publisher. Pin the complete resource tree at build time.
            var digest = SHA256()
            for key in sealed.keys.sorted(by: { $0.utf8.lexicographicallyPrecedes($1.utf8) }) {
                guard let hash = (sealed[key] as? [String:Any])?["hash2"] as? Data else { throw Stop("组件缺少签名摘要。") }
                digest.update(data: Data((key + "\0").utf8))
                digest.update(data: hash)
            }
            guard digest.finalize().map({ String(format: "%02x", $0) }).joined() ==
                    "__RESOURCES_SHA256__"
            else { throw Stop("工坊组件与本版资源摘要不符。\n\(url.path)") }
        }
        var code: SecStaticCode?
        var details: CFDictionary?
        let flags = SecCSFlags(rawValue: kSecCSCheckAllArchitectures | kSecCSCheckNestedCode | kSecCSStrictValidate)
        guard SecStaticCodeCreateWithPath(url as CFURL, [], &code) == errSecSuccess, let code,
              SecStaticCodeCheckValidity(code, flags, nil) == errSecSuccess,
              SecCodeCopySigningInformation(code, [], &details) == errSecSuccess,
              let fields = details as? [String: Any], fields[kSecCodeInfoIdentifier as String] as? String == bundleID,
              let hash = fields[kSecCodeInfoUnique as String] as? Data, !hash.isEmpty,
              let s = try item(url) else { throw Stop("程序签名或内容校验失败。\n\(url.path)") }
        let cd = hash.map { String(format: "%02x", $0) }.joined()
        guard published || matching == nil || matching == cd else {
            throw Stop("同版本的签名摘要不符，不能接管。\n\(url.path)")
        }
        let sibling = url.deletingLastPathComponent().appendingPathComponent("工坊数据")
        let portable = try item(sibling) != nil
        return Copy(path: url.path, identifier: bundleID, signature: cd, build: version, device: s.st_dev, inode: s.st_ino,
                    version: short, portable: portable)
    }

    func checkLocation(_ url: URL, installing: Bool = true) throws {
        let parent = url.deletingLastPathComponent()
        try Self.directory(parent)
        let lower = url.path.lowercased()
        let disallowed = [state, dataRoot, support.appendingPathComponent("LegionOpen")]
        guard url.pathExtension.lowercased() == "app",
              !parent.pathComponents.contains(where: { $0.lowercased().hasSuffix(".app") || $0 == ".Trash" || $0 == ".Trashes" }),
              !parent.path.lowercased().hasPrefix(support.path.lowercased() + "/河狸工坊"),
              !disallowed.contains(where: { lower.hasPrefix($0.path.lowercased() + "/") }),
              !installing || !parent.pathComponents.contains("AppTranslocation"),
              !installing || !lower.hasPrefix(source.path.lowercased() + "/"),
              !installing || !source.path.lowercased().hasPrefix(lower + "/") else {
            throw Stop("请将程序放在资料、其他应用和系统临时目录之外。\n\(url.path)")
        }
        if installing {
            guard try parent.resourceValues(forKeys: [.volumeIsLocalKey]).volumeIsLocal == true else {
                throw Stop("请选取本机磁盘上的目录。")
            }
        }
    }
    func readReceipt() throws -> Copy? {
        try Self.directory(state, mayBeMissing: true)
        guard let folder = try Self.item(state) else { return nil }
        guard folder.st_uid == getuid(), folder.st_mode & 0o077 == 0 else { throw Stop("安装登记目录权限异常。\n\(state.path)") }
        guard let s = try Self.item(receipt) else { return nil }
        try Self.regular(receipt, limit: 65536)
        guard s.st_uid == getuid(), let value = try? JSONDecoder().decode(Copy.self, from: Data(contentsOf: receipt)),
              value.identifier == Self.identifier, value.path.hasPrefix("/"), value.url.path == value.path,
              value.build <= Self.build else { throw Stop("安装记录异常或已登记更高版本，已停止。\n\(receipt.path)") }
        return value
    }
    func checked(_ url: URL) throws -> Copy {
        try checkLocation(url)
        return try Self.inspect(url, matching: source.signature)
    }
    // A legacy authorization is a location hint only. Never import or rewrite it.
    func managedLocation() throws -> URL? {
        let managed = dataRoot.appendingPathComponent("受管安装")
        try Self.directory(managed, mayBeMissing: true)
        guard try Self.item(managed) != nil else { return nil }
        let marker = managed.appendingPathComponent("安装.json")
        try Self.regular(marker, limit: 1_048_576)
        guard let record = try JSONSerialization.jsonObject(with: Data(contentsOf: marker)) as? [String:Any],
              let anchor = record["anchor"] as? [String:Any], let root = anchor["root"] as? String,
              anchor["home"] as? String == dataRoot.appendingPathComponent("工坊数据").path,
              let suffix = ["/Contents/Resources/core", "/Contents/Resources/原窗套件/源码/core"].first(where: { root.hasSuffix($0) }),
              root.hasPrefix("/") else { throw Stop("无法核准旧资料的程序位置，已保留原记录。\n\(marker.path)") }
        return URL(fileURLWithPath: String(root.dropLast(suffix.count)), isDirectory: true)
    }


    func inventory(known: [URL], record: Copy?, manual: URL? = nil) throws -> Inventory {
        var result = Inventory()
        var paths = [record?.url, try managedLocation(), manual].compactMap { $0 }
        let strong = Set(paths.map(\.path))
        paths += known
        for folder in applications {
            do {
                try Self.directory(folder, mayBeMissing: true)
                if try Self.item(folder) == nil { continue }
                for entry in try Self.fm.contentsOfDirectory(at: folder, includingPropertiesForKeys: []) where entry.pathExtension.lowercased() == "app" {
                    // Inspect only likely products. A similar name never grants permission to replace.
                    let named = entry.lastPathComponent.contains("河狸工坊") || entry.lastPathComponent.lowercased().contains("beaverworkshop")
                    if named { paths.append(entry); continue }
                    let contents = entry.appendingPathComponent("Contents")
                    guard (try? Self.directory(contents)) != nil,
                          let info = try? Self.plist(contents.appendingPathComponent("Info.plist")) else { continue }
                    if info["CFBundleIdentifier"] as? String == "org.legionopen.desktop" ||
                        (info["CFBundleIdentifier"] as? String ?? "").hasPrefix("org.legionopen.beaver") ||
                        info["CFBundleExecutable"] as? String == "BeaverWorkshop" ||
                        info["CFBundleName"] as? String == "河狸工坊" { paths.append(entry) }
                }
            } catch { result.warnings.append(error.localizedDescription) }
        }
        // Older public ZIPs could keep their database next to the application.
        let sibling = source.url.deletingLastPathComponent().appendingPathComponent("工坊数据")
        if try Self.item(sibling) != nil {
            result.warnings.append("安装包旁有旧资料，请保留原位置。\n" + sibling.path)
        }
        var seen = Set<String>()
        for url in paths where seen.insert(url.path).inserted {
            do {
                if url.path == source.path && !strong.contains(url.path) { continue }
                // Launch Services may retain a removed download. A missing recorded location still blocks a fresh install.
                if try Self.item(url) == nil && !strong.contains(url.path) {
                    if url.path.hasPrefix("/Volumes/") { result.warnings.append("已知程序所在磁盘可能离线。\n" + url.path) }
                    continue
                }
                let candidate = try checked(url)
                if candidate.sameFile(source) && !strong.contains(url.path) { continue }
                if candidate.build == Self.build && !strong.contains(url.path) {
                    // An extra download is not an installation. The current receipt wins.
                    if record == nil {
                        result.warnings.append("发现未登记的同版副本。请定位原应用，勿把下载件当成已装版。\n" + url.path)
                    }
                    continue
                }
                if let record, record.path == url.path, record != candidate {
                    throw Stop("登记后的程序已变，不能直接接管。\n\(url.path)")
                }
                if !result.copies.contains(where: { $0.sameFile(candidate) }) { result.copies.append(candidate) }
            } catch { result.warnings.append(error.localizedDescription) }
        }
        if let record, !result.copies.contains(where: { $0.sameFile(record) && $0.signature == record.signature }) {
            throw Stop("原安装已移动、离线或校验失败。请恢复原位置再试。\n\(record.path)")
        }
        if result.copies.isEmpty {
            for name in try Self.fm.contentsOfDirectory(atPath: support.path) where
                name == "河狸工坊" || name == "LegionOpen" {
                let hint = name == "LegionOpen" ? "发现独立旧资料，请核对原程序，不自动合并。" : "发现旧资料，请定位原程序。"
                result.warnings.append(hint + "\n" + support.appendingPathComponent(name).path)
            }
        }
        return result
    }

    func lock() throws -> Int32 {
        try Self.directory(support, mayBeMissing: true)
        try Self.fm.createDirectory(at: support, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        if mkdir(state.path, 0o700) != 0 && errno != EEXIST { throw Stop("无法创建本用户的安装登记目录。") }
        let fd = open(state.path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)
        guard fd >= 0, flock(fd, LOCK_EX | LOCK_NB) == 0 else {
            if fd >= 0 { close(fd) }
            throw Stop("另一个窗口正在核对或安装河狸工坊，请稍后重试。")
        }
        return fd
    }

    static func running(_ url: URL) throws -> Bool {
        let count = proc_listallpids(nil, 0)
        guard count > 0 else { throw Stop("无法确认程序是否已退出。") }
        var pids = [pid_t](repeating: 0, count: Int(count) + 128)
        let bytes = Int32(pids.count * MemoryLayout<pid_t>.stride)
        let n = proc_listallpids(&pids, bytes)
        guard n > 0, n < pids.count else { throw Stop("无法核对运行状态，请稍后重试。") }
        var buffer = [CChar](repeating: 0, count: 4096)
        let root = url.path + "/"
        for pid in pids.prefix(Int(n)) where pid != getpid() && pid > 0 {
            if proc_pidpath(pid, &buffer, 4096) > 0, String(cString: buffer).hasPrefix(root) { return true }
        }
        return false
    }

    // Resolve an existing portable home only alongside the explicitly selected application.
    func checkData(for app: Copy? = nil) throws {
        let selected = app ?? source
        let root = selected.portable ? selected.url.deletingLastPathComponent() : dataRoot
        let home = root.appendingPathComponent("工坊数据")
        if selected.portable {
            guard try Self.item(dataRoot.appendingPathComponent("工坊数据")) == nil,
                  try Self.item(dataRoot.appendingPathComponent("受管安装")) == nil,
                  try Self.item(home.appendingPathComponent("legion.sqlite3")) != nil
            else { throw Stop("存在多处或不完整的工坊资料，请核准原位置，不自动合并。") }
        }
        try Self.directory(home, mayBeMissing: true)
        let db = home.appendingPathComponent("legion.sqlite3")
        guard try Self.item(home.appendingPathComponent(".freeze")) == nil else {
            throw Stop("资料切换尚未结束，请保留原程序。\n" + home.path)
        }
        if try Self.item(db) == nil {
            let other = try ["受管安装", "日记运行", "日记数据"].contains { try Self.item(dataRoot.appendingPathComponent($0)) != nil }
            let empty = try Self.item(home) == nil || Self.fm.contentsOfDirectory(atPath: home.path).isEmpty
            guard !other && empty else { throw Stop("原资料库缺失，禁止另建空库。\n" + home.path) }
            return
        }
        try Self.regular(db)
        for ext in ["-wal","-shm","-journal"] {
            let side = home.appendingPathComponent("legion.sqlite3" + ext)
            if try Self.item(side) != nil { try Self.regular(side) }
        }
        let file = try FileHandle(forReadingFrom: db)
        defer { try? file.close() }
        guard let header = try file.read(upToCount: 100), header.count == 100,
              header.prefix(16) == Data("SQLite format 3\0".utf8),
              header[60..<63].elementsEqual([0,0,0]), (1...4).contains(header[63]) else {
            throw Stop("资料库格式或代次无法核准，请从原程序核对。\n" + home.path)
        }
    }

    func register(_ app: Copy, replacing previous: Copy?) throws {
        try checkData(for: app)
        if let previous, previous.path != app.path, try Self.running(previous.url) {
            throw Stop("请先退出原登记位置的河狸工坊。\n\(previous.path)")
        }
        guard app.build == Self.build, try checked(app.url) == app, try readReceipt() == previous else {
            throw Stop("登记或应用在检查后发生了变化，请重新打开。")
        }
        try JSONEncoder().encode(app).write(to: receipt, options: [.atomic])
    }

    // Only import the closed, known 0.1.9 ledger. Never merge or import live grants.
    func preserveLegacy(_ old: Copy) throws -> URL? {
        guard old.identifier == "org.legionopen.desktop", old.version == "0.1.9", !old.portable else { return nil }
        let legacy = support.appendingPathComponent("LegionOpen")
        let file = legacy.appendingPathComponent("legion.sqlite3")
        try Self.directory(legacy, mayBeMissing: true)
        guard try Self.item(file) != nil else { return nil }
        let target = dataRoot.appendingPathComponent("工坊数据")
        guard try Self.item(target) == nil, try Self.item(dataRoot.appendingPathComponent("受管安装")) == nil else {
            throw Stop("同时检测到旧库和新资料，保留两处并停止。")
        }
        func readClosed() throws -> Data {
            try Self.regular(file, limit: 536870912)
            guard try Self.item(file)?.st_uid == getuid(), try !Self.running(old.url) else { throw Stop("请先退出原工坊再升级。") }
            for suffix in ["-wal","-journal","-shm"] {
                guard try Self.item(legacy.appendingPathComponent("legion.sqlite3" + suffix)) == nil else { throw Stop("旧资料仍在使用，请先在旧版完成任务并退出。") }
            }
            return try Data(contentsOf:file)
        }
        let first = try readClosed()
        guard first.count >= 100, first.prefix(16) == Data("SQLite format 3\0".utf8), first[60..<63].allSatisfy({ $0 == 0 }), (1...3).contains(first[63]) else { throw Stop("无法核实旧版资料格式，保留原库。") }
        try Self.fm.createDirectory(at:dataRoot,withIntermediateDirectories:true,attributes:[.posixPermissions:0o700])
        try Self.directory(dataRoot)
        let stage = dataRoot.appendingPathComponent(".import-" + UUID().uuidString)
        try Self.fm.createDirectory(at:stage,withIntermediateDirectories:false,attributes:[.posixPermissions:0o700])
        let copy = stage.appendingPathComponent("legion.sqlite3")
        try first.write(to:copy,options:.withoutOverwriting)
        guard try Data(contentsOf:copy) == first, try readClosed() == first else { throw Stop("旧库已变动，原资料保留。") }
        try Self.fm.moveItem(at:stage,to:target)
        return target
    }

    // A hidden non-app sibling becomes the backup in a single, same-volume directory swap.
    // The old directory is never copied into the new app and is never deleted.
    @discardableResult
    func install(at destination: URL, old: Copy?, previous: Copy?) throws -> URL? {
        try checkLocation(destination)
        if let old {
            try checkData(for: old)
        } else {
            guard try Self.item(destination.deletingLastPathComponent().appendingPathComponent("工坊数据")) == nil
            else { throw Stop("目标旁有未登记的旧资料，请先定位原程序。") }
            try checkData()
        }
        guard try readReceipt() == previous, try Self.inspect(source.url) == source else {
            throw Stop("安装来源或记录已变化，请重试。")
        }
        if let old {
            guard old.path == destination.path, old.build <= source.build, !old.sameFile(source),
                  try checked(destination) == old else { throw Stop("原程序已变化，已停止替换。") }
            guard try !Self.running(destination) else { throw Stop("请先完全退出正在运行的河狸工坊及其子程序。\n\(destination.path)") }
        } else {
            guard previous == nil, try Self.item(destination) == nil else { throw Stop("位置已被占用，请核对原程序。") }
        }
        let parent = destination.deletingLastPathComponent()
        let fd = open(parent.path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)
        guard fd >= 0 else { throw Stop("无法打开安装目录。\n\(parent.path)") }
        defer { close(fd) }
        var dir = stat()
        guard fstat(fd, &dir) == 0, access(parent.path, W_OK | X_OK) == 0 else { throw Stop("请选择当前用户可写的目录。") }
        let stage = parent.appendingPathComponent(".河狸工坊-\(UUID().uuidString).backup", isDirectory: true)
        let name = destination.lastPathComponent, temporary = stage.lastPathComponent
        try Self.fm.copyItem(at: source.url, to: stage)
        let created = try Self.item(stage)
        var disposable = true
        defer {
            if disposable, let created, let current = try? Self.item(stage),
               current.st_dev == created.st_dev, current.st_ino == created.st_ino {
                try? Self.fm.removeItem(at: stage)
            }
        }
        let next = try Self.inspect(stage, matching: source.signature, staged: true)
        guard next.build == source.build, next.device == dir.st_dev,
              try Self.item(parent)?.st_ino == dir.st_ino, try Self.item(parent)?.st_dev == dir.st_dev,
              try readReceipt() == previous else { throw Stop("暂存或目录核验失败，原程序未动。") }
        if let old {
            guard try checked(destination) == old else { throw Stop("原程序在安装期间有变化。") }
        }
        guard try !Self.running(destination) else { throw Stop("请先完全退出正在运行的河狸工坊及其子程序。\n\(destination.path)") }
        let imported = try old.flatMap { try preserveLegacy($0) }
        var completed = false
        defer {
            if !completed, let imported {
                try? Self.fm.moveItem(at: imported, to:dataRoot.appendingPathComponent(".preserved-" + UUID().uuidString))
            }
        }
        guard renameatx_np(fd, temporary, fd, name, UInt32(old == nil ? RENAME_EXCL : RENAME_SWAP)) == 0 else {
            throw Stop("此目录无法安全切换，原程序未动。请检查写权限和磁盘空间。")
        }
        disposable = false
        do {
            let installed = try checked(destination)
            guard installed.sameFile(next), installed.build == source.build, installed.portable == (old?.portable ?? false),
                  try Self.item(stage)?.st_ino == old?.inode else { throw Stop("切换后文件身份不符。") }
            #if INSTALL_TESTS
            try Self.afterSwap?()
            #endif
            try register(installed, replacing: previous)
            completed = true
            return old == nil ? nil : stage
        } catch {
            let rollback = old == nil
                ? renameatx_np(fd, name, fd, temporary, UInt32(RENAME_EXCL))
                : renameatx_np(fd, temporary, fd, name, UInt32(RENAME_SWAP))
            guard rollback == 0 else { throw Stop("回滚受阻，请保留并核对以下位置。\n\(destination.path)\n\(stage.path)") }
            disposable = true
            throw Stop("安装未完成，程序已回滚。\n\(error.localizedDescription)")
        }
    }
    #if INSTALL_TESTS
    static var afterSwap: (() throws -> Void)?
    #endif


    // MARK: - Finder entry and native dialogs
    private static func ask(_ title: String, _ message: String, _ buttons: [String], choices: [Copy] = []) -> Int {
        NSApp.activate(ignoringOtherApps: true)
        let alert = NSAlert()
        alert.messageText = title
        let list = choices.enumerated().map { "\($0.offset + 1). \($0.element.label)" }.joined(separator: "\n\n")
        let text = list.isEmpty ? message : list + "\n\n" + message
        let picker = NSPopUpButton(frame: NSRect(x: 0, y: 0, width: 510, height: 28))
        if text.count > 280 || !choices.isEmpty {
            let view = NSView(frame: NSRect(x: 0, y: 0, width: 510, height: 250))
            let scroll = NSScrollView(frame: NSRect(x: 0, y: choices.isEmpty ? 0 : 36, width: 510, height: 210))
            scroll.hasVerticalScroller = true
            let label = NSTextView(frame: scroll.bounds)
            label.isEditable = false
            label.isVerticallyResizable = true
            label.textContainer?.widthTracksTextView = true
            label.font = .systemFont(ofSize: 13)
            label.string = text
            scroll.documentView = label
            view.addSubview(scroll)
            if !choices.isEmpty {
                picker.addItem(withTitle: "请选择要处理的位置")
                for (i, copy) in choices.enumerated() { picker.addItem(withTitle: "\(i+1). \(copy.version)  \(copy.path)") }
                view.addSubview(picker)
            }
            alert.accessoryView = view
        } else { alert.informativeText = text }
        for button in buttons { alert.addButton(withTitle: button) }
        let selected = alert.runModal().rawValue - NSApplication.ModalResponse.alertFirstButtonReturn.rawValue
        if !choices.isEmpty { return selected == 0 ? picker.indexOfSelectedItem - 1 : -1 }
        return selected
    }

    private static func locate(app: Bool) -> URL? {
        let panel = NSOpenPanel()
        panel.title = app ? "选择已有的河狸工坊.app" : "选择安装河狸工坊的文件夹"
        panel.canChooseDirectories = !app
        panel.canChooseFiles = app
        panel.canCreateDirectories = !app
        panel.resolvesAliases = false
        panel.allowsMultipleSelection = false
        if app { panel.allowedContentTypes = [.applicationBundle] }
        return panel.runModal() == .OK ? panel.url : nil
    }

    private static func known() -> [URL] {
        ids.flatMap { NSWorkspace.shared.urlsForApplications(withBundleIdentifier: $0) } +
        NSWorkspace.shared.runningApplications.filter { $0.bundleIdentifier == "org.legionopen.desktop" || ($0.bundleIdentifier ?? "").hasPrefix("org.legionopen.beaver") }.compactMap(\.bundleURL)
    }

    static func checkRegisteredStartup() throws {
        let gate = try WorkshopInstall(source: Bundle.main.bundleURL,
            support: fm.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support"), applications: [])
        guard try gate.readReceipt() == gate.source else { throw Stop("请从登记的程序位置执行启动检查。") }
        try gate.checkData()
    }

    static func start() -> Bool {
        do {
            let home = fm.homeDirectoryForCurrentUser
            let gate = try WorkshopInstall(source: Bundle.main.bundleURL, support: home.appendingPathComponent("Library/Application Support"),
                applications: [home.appendingPathComponent("Applications"), URL(fileURLWithPath: "/Applications")])
            let fd = try gate.lock()
            defer { close(fd) }
            let record = try gate.readReceipt()
            if record == gate.source {
                try gate.checkData()
                if let active = NSRunningApplication.runningApplications(withBundleIdentifier: identifier).first(where: {
                    $0.processIdentifier != getpid() && $0.bundleURL?.path == gate.source.path
                }) {
                    active.activate()
                    exit(0)
                }
                return true
            }
            guard let destination = try gate.choose(previous: record) else { exit(0) }
            if destination == gate.source { return true }
            guard try gate.readReceipt() == destination, try gate.checked(destination.url) == destination else {
                throw Stop("安装记录与准备打开的应用不符，请重新核对。")
            }
            // Do not let Launch Services substitute the already running installer with the same bundle ID.
            let config = NSWorkspace.OpenConfiguration()
            config.allowsRunningApplicationSubstitution = false
            NSWorkspace.shared.openApplication(at: destination.url, configuration: config) { app, error in
                DispatchQueue.main.async {
                    if app?.bundleURL?.path != destination.path || error != nil {
                        _ = ask("请从已核准的位置打开河狸工坊", destination.label + "\n" + (error?.localizedDescription ?? ""), ["知道了"])
                    }
                    exit(0)
                }
            }
            return false
        } catch {
            _ = ask("无法打开河狸工坊", error.localizedDescription, ["关闭"])
            exit(1)
        }
    }

    private func choose(previous: Copy?) throws -> Copy? {
        let scan = try inventory(known: Self.known(), record: previous)
        let warning = scan.warnings.joined(separator: "\n")
        let select = "定位已有应用…"
        var target: Copy?
        var manual = false
        if scan.copies.count > 1 {
            let i = Self.ask("发现多处河狸工坊，请选一个位置", "只处理选中的程序，其他位置保留。\n" + warning,
                             ["继续", "取消"], choices: scan.copies)
            guard scan.copies.indices.contains(i) else { return nil }
            target = scan.copies[i]
        } else if let only = scan.copies.first {
            target = only
        } else if !scan.canInstall {
            guard Self.ask("需要核对原安装位置", warning + "\n请选取同一通道的原程序。不会新装或接管其他版本。", [select, "取消"]) == 0 else { return nil }
            manual = true
        } else {
            let folder = applications[0]
            let response = Self.ask("安装河狸工坊 0.1.18", "默认安装到\n\(folder.path)/\(Self.title)\n\n用过旧版且没有自动找到时，请先定位已有应用。",
                                    ["安装", "选择其他文件夹…", select, "取消"])
            if response == 2 { manual = true }
            else {
                guard response == 0 || response == 1, let dir = response == 0 ? folder : Self.locate(app: false) else { return nil }
                let url = dir.appendingPathComponent(Self.title, isDirectory: true)
                guard try inventory(known: Self.known(), record: readReceipt()).canInstall else { throw Stop("发现新的安装或资料记录，请重新打开核对。") }
                if response == 0, try Self.item(dir) == nil {
                    try Self.fm.createDirectory(at: dir, withIntermediateDirectories: false)
                }
                if try Self.item(url) == nil {
                    try install(at: url, old: nil, previous: nil)
                    return try checked(url)
                }
                let existing = try checked(url)
                if existing.sameFile(source) {
                    try register(source, replacing: nil)
                    return source
                }
                target = existing
            }
        }
        if manual {
            guard let url = Self.locate(app: true) else { return nil }
            target = try checked(url)
            guard target?.sameFile(source) != true else { throw Stop("请选原来安装的应用，不能选择本次下载件。") }
        }
        guard let old = target else { return nil }
        let detail = old.label + "\n\n保留原程序备份。首次打开会先备份再升级旧库，暂停新单，须重新采用分工和授权。" +
                     (warning.isEmpty ? "" : "\n\n其他位置未接管\n" + warning)
        let same = old.build == Self.build
        let buttons = same ? (previous == old ? ["打开已装版", "修复", "取消"] : ["确认为原应用并打开", "修复", "取消"]) : ["原位升级", "取消"]
        let response = Self.ask(same ? "已安装河狸工坊" : "升级到 0.1.18", detail, buttons)
        if same && response == 0 {
            if old != previous { try register(old, replacing: previous) }
            return old
        }
        guard response == (same ? 1 : 0) else { return nil }
        try install(at: old.url, old: old, previous: previous)
        guard Self.ask(same ? "河狸工坊已修复" : "已升级到 0.1.18",
                       old.path + "\n\n原资料已保留。旧授权未沿用，如需委托请另行核准。", ["打开河狸工坊", "完成"]) == 0 else { return nil }
        return try checked(old.url)
    }
}

