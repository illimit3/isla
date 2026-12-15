import AppKit
import CoreGraphics
import CoreImage
import CoreMedia
import CoreVideo
import Foundation
import QuartzCore
import ScreenCaptureKit

// MARK: - Native Skydive Visual Overlay (click-through transparent fullscreen HUD)

struct OverlayCommand: Decodable {
    var type: String          // "click", "box", "status", "clear", "quit"
    var x: CGFloat?
    var y: CGFloat?
    var w: CGFloat?
    var h: CGFloat?
    var label: String?
    var color: String?        // "blue", "mint", "orange", "red"
}

class OverlayCanvasView: NSView {
    struct TargetMarker {
        var rect: NSRect
        var isPoint: Bool
        var label: String
        var color: NSColor
        var createdAt: Date
    }

    var markers: [TargetMarker] = []
    var statusText: String = "Skydive Live Stream"
    var statusColor: NSColor = .systemCyan
    var showBorder: Bool = true

    override func draw(_ dirtyRect: NSRect) {
        NSColor.clear.setFill()
        dirtyRect.fill()

        // Subtle glowing viewport edge so user knows live stream is active
        if showBorder {
            let borderPath = NSBezierPath(roundedRect: bounds.insetBy(dx: 2, dy: 2), xRadius: 12, yRadius: 12)
            borderPath.lineWidth = 3.0
            statusColor.withAlphaComponent(0.35).setStroke()
            borderPath.stroke()
        }

        // Top-right compact floating status badge
        if !statusText.isEmpty {
            let attrs: [NSAttributedString.Key: Any] = [
                .font: NSFont.monospacedSystemFont(ofSize: 12, weight: .semibold),
                .foregroundColor: NSColor.white,
            ]
            let size = (statusText as NSString).size(withAttributes: attrs)
            let pillW = size.width + 24
            let pillH: CGFloat = 26
            let pillRect = NSRect(x: bounds.width - pillW - 18, y: bounds.height - pillH - 42, width: pillW, height: pillH)
            let pillPath = NSBezierPath(roundedRect: pillRect, xRadius: 13, yRadius: 13)
            NSColor.black.withAlphaComponent(0.76).setFill()
            pillPath.fill()
            statusColor.withAlphaComponent(0.85).setStroke()
            pillPath.lineWidth = 1.2
            pillPath.stroke()

            let dotRect = NSRect(x: pillRect.minX + 8, y: pillRect.midY - 3.5, width: 7, height: 7)
            statusColor.setFill()
            NSBezierPath(ovalIn: dotRect).fill()

            (statusText as NSString).draw(
                at: NSPoint(x: pillRect.minX + 19, y: pillRect.midY - size.height / 2.0),
                withAttributes: attrs
            )
        }

        // Draw active click/box annotations
        let now = Date()
        markers.removeAll { now.timeIntervalSince($0.createdAt) > 2.2 }
        for m in markers {
            let age = CGFloat(now.timeIntervalSince(m.createdAt))
            let alpha = max(0.0, 1.0 - age / 2.2)
            if m.isPoint {
                let r: CGFloat = 14 + age * 18
                let circleRect = NSRect(x: m.rect.midX - r, y: m.rect.midY - r, width: r * 2, height: r * 2)
                let ring = NSBezierPath(ovalIn: circleRect)
                m.color.withAlphaComponent(0.22 * alpha).setFill()
                ring.fill()
                m.color.withAlphaComponent(0.95 * alpha).setStroke()
                ring.lineWidth = 2.4
                ring.stroke()

                let core = NSBezierPath(ovalIn: NSRect(x: m.rect.midX - 4, y: m.rect.midY - 4, width: 8, height: 8))
                m.color.withAlphaComponent(alpha).setFill()
                core.fill()
            } else {
                let box = NSBezierPath(roundedRect: m.rect, xRadius: 8, yRadius: 8)
                m.color.withAlphaComponent(0.14 * alpha).setFill()
                box.fill()
                m.color.withAlphaComponent(0.92 * alpha).setStroke()
                box.lineWidth = 2.2
                box.stroke()
            }

            if !m.label.isEmpty {
                let attrs: [NSAttributedString.Key: Any] = [
                    .font: NSFont.systemFont(ofSize: 12, weight: .semibold),
                    .foregroundColor: NSColor.white.withAlphaComponent(alpha),
                ]
                let sz = (m.label as NSString).size(withAttributes: attrs)
                let tagRect = NSRect(
                    x: min(bounds.width - sz.width - 20, max(10, m.rect.midX - sz.width / 2.0 - 8)),
                    y: min(bounds.height - 60, m.rect.maxY + 12),
                    width: sz.width + 16,
                    height: sz.height + 8
                )
                let tagPath = NSBezierPath(roundedRect: tagRect, xRadius: 7, yRadius: 7)
                NSColor.black.withAlphaComponent(0.80 * alpha).setFill()
                tagPath.fill()
                (m.label as NSString).draw(at: NSPoint(x: tagRect.minX + 8, y: tagRect.minY + 4), withAttributes: attrs)
            }
        }
    }
}

// MARK: - ScreenCaptureKit Live Frame Streamer

class LiveFrameOutput: NSObject, SCStreamOutput, SCStreamDelegate {
    private let ciContext = CIContext(options: [.useSoftwareRenderer: false])
    private let socketPath: String
    private let jpegQuality: CGFloat
    private let maxWidth: Int
    private var frameCount: UInt64 = 0
    private var serverFD: Int32 = -1
    private var clientFDs: [Int32] = []
    private let lock = NSLock()
    private var running = true

    init(socketPath: String, maxWidth: Int, jpegQuality: CGFloat) {
        self.socketPath = socketPath
        self.maxWidth = maxWidth
        self.jpegQuality = jpegQuality
        super.init()
        setupUnixSocket()
    }

    private func setupUnixSocket() {
        unlink(socketPath)
        serverFD = socket(AF_UNIX, SOCK_STREAM, 0)
        guard serverFD >= 0 else { return }
        var addr = sockaddr_un()
        addr.sun_family = sa_family_t(AF_UNIX)
        let sunPathSize = MemoryLayout.size(ofValue: addr.sun_path)
        withUnsafeMutablePointer(to: &addr.sun_path.0) { ptr in
            _ = socketPath.withCString { cstr in
                strncpy(ptr, cstr, sunPathSize - 1)
            }
        }
        let len = socklen_t(MemoryLayout<sockaddr_un>.size)
        let bindRes = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                Darwin.bind(serverFD, $0, len)
            }
        }
        if bindRes == 0 {
            listen(serverFD, 4)
            DispatchQueue.global(qos: .utility).async { [weak self] in
                self?.acceptLoop()
            }
        }
    }

    private func acceptLoop() {
        while running && serverFD >= 0 {
            let cfd = accept(serverFD, nil, nil)
            if cfd >= 0 {
                // Disable SIGPIPE on client socket
                var one: Int32 = 1
                setsockopt(cfd, SOL_SOCKET, SO_NOSIGPIPE, &one, socklen_t(MemoryLayout<Int32>.size))
                lock.lock()
                clientFDs.append(cfd)
                lock.unlock()
            } else {
                usleep(50_000)
            }
        }
    }

    func shutdown() {
        running = false
        lock.lock()
        for fd in clientFDs { close(fd) }
        clientFDs.removeAll()
        lock.unlock()
        if serverFD >= 0 {
            close(serverFD)
            serverFD = -1
        }
        unlink(socketPath)
    }

    private func writeAll(fd: Int32, bytes: UnsafeRawPointer, count: Int) -> Bool {
        var sent = 0
        while sent < count {
            let n = send(fd, bytes.advanced(by: sent), count - sent, 0)
            if n <= 0 { return false }
            sent += n
        }
        return true
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer sampleBuffer: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .screen, sampleBuffer.isValid else { return }
        guard let pixelBuffer = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }

        lock.lock()
        let hasClients = !clientFDs.isEmpty
        lock.unlock()
        guard hasClients else { return }

        let ciImage = CIImage(cvPixelBuffer: pixelBuffer)
        let origW = ciImage.extent.width
        let origH = ciImage.extent.height
        guard origW > 0 && origH > 0 else { return }

        let scale = origW > CGFloat(maxWidth) ? CGFloat(maxWidth) / origW : 1.0
        let targetImage = scale < 1.0
            ? ciImage.transformed(by: CGAffineTransform(scaleX: scale, y: scale))
            : ciImage

        let w = UInt16(max(1, Int(targetImage.extent.width)))
        let h = UInt16(max(1, Int(targetImage.extent.height)))

        guard let colorSpace = CGColorSpace(name: CGColorSpace.sRGB),
              let jpegData = ciContext.jpegRepresentation(
                  of: targetImage,
                  colorSpace: colorSpace,
                  options: [kCGImageDestinationLossyCompressionQuality as CIImageRepresentationOption: jpegQuality]
              ) else {
            return
        }

        frameCount += 1
        let tsMs = UInt64(Date().timeIntervalSince1970 * 1000.0)
        var header = Data(capacity: 16)
        var payloadLen = UInt32(jpegData.count).bigEndian
        var tsBE = tsMs.bigEndian
        var wBE = w.bigEndian
        var hBE = h.bigEndian
        header.append(Data(bytes: &payloadLen, count: 4))
        header.append(Data(bytes: &tsBE, count: 8))
        header.append(Data(bytes: &wBE, count: 2))
        header.append(Data(bytes: &hBE, count: 2))

        var packet = Data(capacity: 16 + jpegData.count)
        packet.append(header)
        packet.append(jpegData)

        lock.lock()
        var alive: [Int32] = []
        packet.withUnsafeBytes { rawBuf in
            guard let base = rawBuf.baseAddress else { return }
            for fd in clientFDs {
                if writeAll(fd: fd, bytes: base, count: packet.count) {
                    alive.append(fd)
                } else {
                    close(fd)
                }
            }
        }
        clientFDs = alive
        lock.unlock()
    }
}

// MARK: - Main Controller

@MainActor
class SkydiveAppController: NSObject, NSApplicationDelegate {
    private var overlayWindow: NSWindow!
    private var canvas: OverlayCanvasView!
    private var scStream: SCStream?
    private var frameOutput: LiveFrameOutput?
    private var lastEscTime: Date = .distantPast
    private var redrawTimer: Timer?

    private let socketPath: String
    private let fps: Int
    private let maxWidth: Int
    private let jpegQuality: CGFloat
    private let enableOverlay: Bool

    init(socketPath: String, fps: Int, maxWidth: Int, jpegQuality: CGFloat, enableOverlay: Bool) {
        self.socketPath = socketPath
        self.fps = fps
        self.maxWidth = maxWidth
        self.jpegQuality = jpegQuality
        self.enableOverlay = enableOverlay
        super.init()
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        if enableOverlay {
            setupOverlayWindow()
            redrawTimer = Timer.scheduledTimer(withTimeInterval: 1.0 / 24.0, repeats: true) { [weak self] _ in
                Task { @MainActor in
                    self?.canvas.needsDisplay = true
                }
            }
        }
        setupGlobalInterruptMonitor()
        startStdinCommandLoop()

        Task {
            await startScreenCapture()
        }
    }

    func applicationWillTerminate(_ notification: Notification) {
        frameOutput?.shutdown()
    }

    private func setupOverlayWindow() {
        let screen = NSScreen.main ?? NSScreen.screens.first!
        overlayWindow = NSWindow(
            contentRect: screen.frame,
            styleMask: [.borderless],
            backing: .buffered,
            defer: false
        )
        overlayWindow.level = .screenSaver
        overlayWindow.isOpaque = false
        overlayWindow.backgroundColor = .clear
        overlayWindow.hasShadow = false
        overlayWindow.ignoresMouseEvents = true
        overlayWindow.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]

        canvas = OverlayCanvasView(frame: NSRect(origin: .zero, size: screen.frame.size))
        overlayWindow.contentView = canvas
        overlayWindow.orderFrontRegardless()
    }

    private func setupGlobalInterruptMonitor() {
        // Double-Esc instantly interrupts AI execution (Skydive safety floor)
        NSEvent.addGlobalMonitorForEvents(matching: .keyDown) { [weak self] event in
            guard let self = self else { return }
            if event.keyCode == 53 { // Escape
                let now = Date()
                if now.timeIntervalSince(self.lastEscTime) < 0.45 {
                    self.emitEvent(["event": "human_interrupt", "reason": "double_esc"])
                    self.lastEscTime = .distantPast
                } else {
                    self.lastEscTime = now
                }
            }
        }
    }

    private func emitEvent(_ dict: [String: Any]) {
        if let data = try? JSONSerialization.data(withJSONObject: dict),
           let line = String(data: data, encoding: .utf8) {
            print(line)
            fflush(stdout)
        }
    }

    private func startStdinCommandLoop() {
        DispatchQueue.global(qos: .userInteractive).async { [weak self] in
            while let line = readLine() {
                guard let data = line.data(using: .utf8),
                      let cmd = try? JSONDecoder().decode(OverlayCommand.self, from: data) else {
                    continue
                }
                Task { @MainActor in
                    self?.handleOverlayCommand(cmd)
                }
            }
            Task { @MainActor in
                self?.frameOutput?.shutdown()
                NSApp.terminate(nil)
            }
        }
    }

    private func nsColor(from name: String?) -> NSColor {
        switch name {
        case "mint": return .systemMint
        case "orange": return .systemOrange
        case "red": return .systemRed
        default: return .systemCyan
        }
    }

    private func handleOverlayCommand(_ cmd: OverlayCommand) {
        if cmd.type == "quit" {
            frameOutput?.shutdown()
            NSApp.terminate(nil)
            return
        }
        guard enableOverlay, let screen = NSScreen.main ?? NSScreen.screens.first else { return }
        let sh = screen.frame.height
        let col = nsColor(from: cmd.color)

        switch cmd.type {
        case "click":
            if let x = cmd.x, let y = cmd.y {
                // Convert top-left screen coords (Quartz/CG) to AppKit bottom-left coords
                let ay = sh - y
                canvas.markers.append(.init(
                    rect: NSRect(x: x - 16, y: ay - 16, width: 32, height: 32),
                    isPoint: true,
                    label: cmd.label ?? "",
                    color: col,
                    createdAt: Date()
                ))
            }
        case "box":
            if let x = cmd.x, let y = cmd.y, let w = cmd.w, let h = cmd.h {
                let ay = sh - y - h
                canvas.markers.append(.init(
                    rect: NSRect(x: x, y: ay, width: w, height: h),
                    isPoint: false,
                    label: cmd.label ?? "",
                    color: col,
                    createdAt: Date()
                ))
            }
        case "status":
            canvas.statusText = cmd.label ?? ""
            canvas.statusColor = col
        case "clear":
            canvas.markers.removeAll()
        default:
            break
        }
        canvas.needsDisplay = true
    }

    private func startScreenCapture() async {
        do {
            let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
            guard let display = content.displays.first else {
                emitEvent(["event": "error", "message": "No display found"])
                return
            }
            // Exclude our own overlay window so the model sees a clean desktop
            let selfPID = ProcessInfo.processInfo.processIdentifier
            let excluded = content.applications.filter { $0.processID == selfPID }
            let filter = SCContentFilter(display: display, excludingApplications: excluded, exceptingWindows: [])

            let cfg = SCStreamConfiguration()
            cfg.width = display.width
            cfg.height = display.height
            cfg.minimumFrameInterval = CMTime(value: 1, timescale: CMTimeScale(max(1, fps)))
            cfg.queueDepth = 3
            cfg.showsCursor = true
            cfg.pixelFormat = kCVPixelFormatType_32BGRA

            let out = LiveFrameOutput(socketPath: socketPath, maxWidth: maxWidth, jpegQuality: jpegQuality)
            self.frameOutput = out

            let stream = SCStream(filter: filter, configuration: cfg, delegate: out)
            try stream.addStreamOutput(out, type: .screen, sampleHandlerQueue: DispatchQueue(label: "isla.skydive.frames", qos: .userInteractive))
            try await stream.startCapture()
            self.scStream = stream

            emitEvent([
                "event": "ready",
                "socket": socketPath,
                "fps": fps,
                "display_w": display.width,
                "display_h": display.height,
            ])
        } catch {
            emitEvent(["event": "error", "message": "ScreenCaptureKit failed: \(error.localizedDescription)"])
        }
    }
}

// MARK: - CLI Argument Parsing

var sockPath = "/tmp/isla_skydive.sock"
var targetFPS = 4
var maxW = 1024
var quality: CGFloat = 0.72
var useOverlay = true

let args = CommandLine.arguments
var i = 1
while i < args.count {
    switch args[i] {
    case "--socket":
        if i + 1 < args.count { sockPath = args[i + 1]; i += 1 }
    case "--fps":
        if i + 1 < args.count, let v = Int(args[i + 1]) { targetFPS = max(1, min(15, v)); i += 1 }
    case "--max-width":
        if i + 1 < args.count, let v = Int(args[i + 1]) { maxW = max(480, min(1920, v)); i += 1 }
    case "--quality":
        if i + 1 < args.count, let v = Double(args[i + 1]) { quality = CGFloat(max(0.3, min(0.95, v))); i += 1 }
    case "--no-overlay":
        useOverlay = false
    default:
        break
    }
    i += 1
}

MainActor.assumeIsolated {
    let app = NSApplication.shared
    app.setActivationPolicy(.accessory)
    let controller = SkydiveAppController(
        socketPath: sockPath,
        fps: targetFPS,
        maxWidth: maxW,
        jpegQuality: quality,
        enableOverlay: useOverlay
    )
    app.delegate = controller
    app.run()
}
