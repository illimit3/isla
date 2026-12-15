import AppKit
import ApplicationServices
import CoreGraphics
import Foundation
import QuartzCore

// MARK: - Stdin Commands from Python ECS Engine

struct GhostCommand: Decodable {
    var type: String          // "ghost", "accepted", "status", "clear", "quit"
    var id: String?
    var x: CGFloat?
    var y: CGFloat?
    var w: CGFloat?
    var h: CGFloat?
    var label: String?
    var confidence: Double?
    var steps: Int?
    var tier: String?         // "skill", "qwen4", "rule"
}

// MARK: - Ghost Tab Overlay Canvas (Cursor Tab for macOS)

class GhostTabView: NSView {
    struct GhostBox {
        var id: String
        var rect: NSRect      // AppKit coords
        var label: String
        var confidence: Double
        var steps: Int
        var tier: String
        var createdAt: Date
    }

    struct PulseEffect {
        var center: NSPoint
        var createdAt: Date
    }

    var activeGhost: GhostBox?
    var pulses: [PulseEffect] = []
    var statusPill: String = ""

    override func draw(_ dirtyRect: NSRect) {
        NSColor.clear.setFill()
        dirtyRect.fill()

        let now = Date()

        // Optional subtle top-right status pill
        if !statusPill.isEmpty {
            let attrs: [NSAttributedString.Key: Any] = [
                .font: NSFont.monospacedSystemFont(ofSize: 11, weight: .semibold),
                .foregroundColor: NSColor(white: 0.92, alpha: 0.95),
            ]
            let sz = (statusPill as NSString).size(withAttributes: attrs)
            let pr = NSRect(x: bounds.width - sz.width - 34, y: bounds.height - 64, width: sz.width + 20, height: 22)
            let p = NSBezierPath(roundedRect: pr, xRadius: 11, yRadius: 11)
            NSColor.black.withAlphaComponent(0.72).setFill()
            p.fill()
            NSColor.systemIndigo.withAlphaComponent(0.7).setStroke()
            p.lineWidth = 1.0
            p.stroke()
            (statusPill as NSString).draw(at: NSPoint(x: pr.minX + 10, y: pr.midY - sz.height / 2.0), withAttributes: attrs)
        }

        // Draw active Ghost Tab suggestion (auto-expires after 8.5s)
        if let g = activeGhost {
            let age = now.timeIntervalSince(g.createdAt)
            if age > 8.5 {
                activeGhost = nil
            } else {
                let fade = age > 7.5 ? CGFloat(max(0.0, 8.5 - age)) : 1.0
                let breath = 0.78 + 0.22 * CGFloat(sin(age * 4.5))
                let accent = g.tier == "skill" ? NSColor.systemCyan : NSColor.systemIndigo

                // Outer glow
                let glowRect = g.rect.insetBy(dx: -4, dy: -4)
                let glowPath = NSBezierPath(roundedRect: glowRect, xRadius: 11, yRadius: 11)
                accent.withAlphaComponent(0.14 * breath * fade).setFill()
                glowPath.fill()

                // Crisp ghost target box with dashed border
                let boxPath = NSBezierPath(roundedRect: g.rect, xRadius: 8, yRadius: 8)
                accent.withAlphaComponent(0.10 * fade).setFill()
                boxPath.fill()
                accent.withAlphaComponent(0.92 * breath * fade).setStroke()
                boxPath.lineWidth = 2.0
                let dash: [CGFloat] = [6, 3]
                boxPath.setLineDash(dash, count: 2, phase: CGFloat(age * 16))
                boxPath.stroke()

                // Floating Cursor-Tab style badge: [Tab] label · 92%
                let pct = Int(round(g.confidence * 100))
                let stepTag = g.steps > 1 ? " ×\(g.steps)" : ""
                let text = "Tab ↵  \(g.label)\(stepTag) · \(pct)%"
                let attrs: [NSAttributedString.Key: Any] = [
                    .font: NSFont.systemFont(ofSize: 12, weight: .semibold),
                    .foregroundColor: NSColor.white.withAlphaComponent(fade),
                ]
                let tsz = (text as NSString).size(withAttributes: attrs)
                let pillW = tsz.width + 18
                let pillH: CGFloat = 24
                let px = min(bounds.width - pillW - 12, max(12, g.rect.midX - pillW / 2.0))
                let py = (g.rect.maxY + 8 + pillH < bounds.height - 36) ? (g.rect.maxY + 8) : max(12, g.rect.minY - pillH - 8)
                let pillRect = NSRect(x: px, y: py, width: pillW, height: pillH)
                let pillPath = NSBezierPath(roundedRect: pillRect, xRadius: 8, yRadius: 8)
                NSColor(calibratedWhite: 0.08, alpha: 0.88 * fade).setFill()
                pillPath.fill()
                accent.withAlphaComponent(0.85 * fade).setStroke()
                pillPath.lineWidth = 1.2
                pillPath.stroke()

                (text as NSString).draw(at: NSPoint(x: pillRect.minX + 9, y: pillRect.midY - tsz.height / 2.0), withAttributes: attrs)
            }
        }

        // Draw mint acceptance pulses
        pulses.removeAll { now.timeIntervalSince($0.createdAt) > 0.65 }
        for pl in pulses {
            let age = CGFloat(now.timeIntervalSince(pl.createdAt))
            let alpha = max(0.0, 1.0 - age / 0.65)
            let r: CGFloat = 12 + age * 46
            let ring = NSBezierPath(ovalIn: NSRect(x: pl.center.x - r, y: pl.center.y - r, width: r * 2, height: r * 2))
            NSColor.systemMint.withAlphaComponent(0.28 * alpha).setFill()
            ring.fill()
            NSColor.systemMint.withAlphaComponent(0.95 * alpha).setStroke()
            ring.lineWidth = 2.5
            ring.stroke()
        }
    }
}

// MARK: - Native AX Element Inspector at Screen Point (< 2ms, zero subprocess)

struct ClickedElementInfo {
    var appName: String
    var windowTitle: String
    var role: String
    var label: String
    var frame: CGRect?
}

func inspectElementAt(screenX: CGFloat, screenY: CGFloat) -> ClickedElementInfo {
    let front = NSWorkspace.shared.frontmostApplication
    let appName = front?.localizedName ?? "Unknown"
    var winTitle = ""
    var role = ""
    var label = ""
    var elFrame: CGRect? = nil

    if let pid = front?.processIdentifier {
        let appEl = AXUIElementCreateApplication(pid)
        var focusedWin: CFTypeRef?
        if AXUIElementCopyAttributeValue(appEl, kAXFocusedWindowAttribute as CFString, &focusedWin) == .success,
           let wEl = focusedWin {
            var titleRef: CFTypeRef?
            if AXUIElementCopyAttributeValue(wEl as! AXUIElement, kAXTitleAttribute as CFString, &titleRef) == .success,
               let t = titleRef as? String {
                winTitle = t
            }
        }
    }

    let sysWide = AXUIElementCreateSystemWide()
    var hitEl: AXUIElement?
    if AXUIElementCopyElementAtPosition(sysWide, Float(screenX), Float(screenY), &hitEl) == .success,
       let el = hitEl {
        var rRef: CFTypeRef?
        if AXUIElementCopyAttributeValue(el, kAXRoleAttribute as CFString, &rRef) == .success, let r = rRef as? String {
            role = r
        }
        for attr in [kAXTitleAttribute, kAXDescriptionAttribute, kAXValueAttribute, kAXHelpAttribute] {
            var vRef: CFTypeRef?
            if AXUIElementCopyAttributeValue(el, attr as CFString, &vRef) == .success,
               let s = vRef as? String {
                let trimmed = s.trimmingCharacters(in: .whitespacesAndNewlines)
                if !trimmed.isEmpty {
                    label = String(trimmed.prefix(48))
                    break
                }
            }
        }
        var posRef: CFTypeRef?
        var sizeRef: CFTypeRef?
        if AXUIElementCopyAttributeValue(el, kAXPositionAttribute as CFString, &posRef) == .success,
           AXUIElementCopyAttributeValue(el, kAXSizeAttribute as CFString, &sizeRef) == .success {
            var pt = CGPoint.zero
            var sz = CGSize.zero
            if AXValueGetValue(posRef as! AXValue, .cgPoint, &pt),
               AXValueGetValue(sizeRef as! AXValue, .cgSize, &sz),
               sz.width > 6 && sz.height > 6 && sz.width < 900 && sz.height < 500 {
                elFrame = CGRect(origin: pt, size: sz)
            }
        }
    }

    return ClickedElementInfo(appName: appName, windowTitle: winTitle, role: role, label: label, frame: elFrame)
}

// MARK: - Global Controller with Conditional Tab Interception

final class GhostTabController: NSObject, NSApplicationDelegate {
    private var overlayWindows: [(screen: NSScreen, window: NSWindow, canvas: GhostTabView)] = []
    private var redrawTimer: Timer?
    private var eventTap: CFMachPort?
    private var ignoreNextClickUntil: Date = .distantPast
    fileprivate let stateLock = NSLock()
    fileprivate var currentGhostId: String? = nil

    private var primaryScreenHeight: CGFloat {
        return NSScreen.screens.first?.frame.height ?? 1440
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        setupOverlayWindows()
        setupEventTap()
        startStdinLoop()

        redrawTimer = Timer.scheduledTimer(withTimeInterval: 1.0 / 30.0, repeats: true) { [weak self] _ in
            guard let self = self else { return }
            let anyActive = self.overlayWindows.contains { $0.canvas.activeGhost != nil }
            if !anyActive {
                self.stateLock.lock()
                self.currentGhostId = nil
                self.stateLock.unlock()
            }
            for item in self.overlayWindows {
                item.canvas.needsDisplay = true
            }
        }

        // Report mouse-cursor's current screen so --demo appears right where the user is looking!
        let mouseLoc = NSEvent.mouseLocation
        let activeScreen = NSScreen.screens.first { $0.frame.contains(mouseLoc) } ?? NSScreen.main ?? NSScreen.screens.first!
        let primaryH = primaryScreenHeight
        let qx = Int(activeScreen.frame.midX)
        let qy = Int(primaryH - activeScreen.frame.midY)
        emit([
            "event": "ready",
            "display_w": Int(activeScreen.frame.width),
            "display_h": Int(activeScreen.frame.height),
            "center_x": qx,
            "center_y": qy,
            "screens": NSScreen.screens.count,
            "tap_enabled": eventTap != nil,
        ])
    }

    private func setupOverlayWindows() {
        for screen in NSScreen.screens {
            let win = NSPanel(
                contentRect: screen.frame,
                styleMask: [.borderless, .nonactivatingPanel],
                backing: .buffered,
                defer: false
            )
            win.level = NSWindow.Level(rawValue: Int(CGWindowLevelForKey(.mainMenuWindow)) + 5)
            win.isOpaque = false
            win.backgroundColor = .clear
            win.hasShadow = false
            win.ignoresMouseEvents = true
            win.hidesOnDeactivate = false
            win.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
            win.setFrame(screen.frame, display: true)

            let cv = GhostTabView(frame: NSRect(origin: .zero, size: screen.frame.size))
            cv.wantsLayer = true
            win.contentView = cv
            win.orderFrontRegardless()
            overlayWindows.append((screen, win, cv))
        }
    }

    private func clearAllGhosts() {
        for item in overlayWindows {
            item.canvas.activeGhost = nil
            item.canvas.needsDisplay = true
        }
    }

    fileprivate func emit(_ dict: [String: Any]) {
        if let data = try? JSONSerialization.data(withJSONObject: dict),
           let s = String(data: data, encoding: .utf8) {
            print(s)
            fflush(stdout)
        }
    }

    private func setupEventTap() {
        let mask = (1 << CGEventType.keyDown.rawValue) | (1 << CGEventType.leftMouseDown.rawValue)
        let refcon = Unmanaged.passUnretained(self).toOpaque()
        guard let tap = CGEvent.tapCreate(
            tap: .cgSessionEventTap,
            place: .headInsertEventTap,
            options: .defaultTap,
            eventsOfInterest: CGEventMask(mask),
            callback: { _, type, event, refcon -> Unmanaged<CGEvent>? in
                guard let refcon = refcon else { return Unmanaged.passUnretained(event) }
                let ctrl = Unmanaged<GhostTabController>.fromOpaque(refcon).takeUnretainedValue()
                return ctrl.handleCGEvent(type: type, event: event)
            },
            userInfo: refcon
        ) else {
            return
        }
        eventTap = tap
        let runLoopSource = CFMachPortCreateRunLoopSource(kCFAllocatorDefault, tap, 0)
        CFRunLoopAddSource(CFRunLoopGetCurrent(), runLoopSource, .commonModes)
        CGEvent.tapEnable(tap: tap, enable: true)
    }

    private func handleCGEvent(type: CGEventType, event: CGEvent) -> Unmanaged<CGEvent>? {
        if type == .tapDisabledByTimeout || type == .tapDisabledByUserInput {
            if let tap = eventTap { CGEvent.tapEnable(tap: tap, enable: true) }
            return Unmanaged.passUnretained(event)
        }

        if type == .keyDown {
            let keyCode = event.getIntegerValueField(.keyboardEventKeycode)
            let flags = event.flags
            stateLock.lock()
            let gid = currentGhostId
            stateLock.unlock()

            if let gid = gid {
                // Plain Tab (no Cmd/Ctrl/Option modifiers) accepts the active Ghost Tab suggestion!
                let hasMods = flags.contains(.maskCommand) || flags.contains(.maskControl) || flags.contains(.maskAlternate)
                if keyCode == 48 && !hasMods { // Tab
                    stateLock.lock()
                    currentGhostId = nil
                    stateLock.unlock()
                    ignoreNextClickUntil = Date().addingTimeInterval(0.65)
                    DispatchQueue.main.async { [weak self] in
                        self?.clearAllGhosts()
                    }
                    emit(["event": "tab_accept", "id": gid])
                    return nil // Swallow Tab so it doesn't leak into the focused app
                } else if keyCode == 53 { // Esc dismisses ghost cleanly
                    stateLock.lock()
                    currentGhostId = nil
                    stateLock.unlock()
                    DispatchQueue.main.async { [weak self] in
                        self?.clearAllGhosts()
                    }
                    emit(["event": "ghost_dismiss", "id": gid, "reason": "esc"])
                } else {
                    // Normal typing dismisses ghost non-intrusively without swallowing the key
                    stateLock.lock()
                    currentGhostId = nil
                    stateLock.unlock()
                    DispatchQueue.main.async { [weak self] in
                        self?.clearAllGhosts()
                    }
                    emit(["event": "ghost_dismiss", "id": gid, "reason": "typing"])
                }
            }
        } else if type == .leftMouseDown {
            let loc = event.location // Quartz top-left coordinates
            let isSynthetic = Date() < ignoreNextClickUntil
            stateLock.lock()
            let gid = currentGhostId
            if gid != nil && !isSynthetic {
                currentGhostId = nil
            }
            stateLock.unlock()

            if !isSynthetic {
                DispatchQueue.main.async { [weak self] in
                    self?.clearAllGhosts()
                    let info = inspectElementAt(screenX: loc.x, screenY: loc.y)
                    var payload: [String: Any] = [
                        "event": "user_click",
                        "x": Int(round(loc.x)),
                        "y": Int(round(loc.y)),
                        "ts": Int(Date().timeIntervalSince1970 * 1000),
                        "app": info.appName,
                        "window": info.windowTitle,
                        "role": info.role,
                        "label": info.label,
                    ]
                    if let f = info.frame {
                        payload["box"] = [Int(f.origin.x), Int(f.origin.y), Int(f.size.width), Int(f.size.height)]
                    }
                    if let gid = gid {
                        payload["dismissed_ghost"] = gid
                    }
                    self?.emit(payload)
                }
            }
        }
        return Unmanaged.passUnretained(event)
    }

    private func startStdinLoop() {
        DispatchQueue.global(qos: .userInteractive).async { [weak self] in
            while let line = readLine() {
                guard let data = line.data(using: .utf8),
                      let cmd = try? JSONDecoder().decode(GhostCommand.self, from: data) else {
                    continue
                }
                DispatchQueue.main.async {
                    self?.applyCommand(cmd)
                }
            }
            DispatchQueue.main.async {
                NSApp.terminate(nil)
            }
        }
    }

    private func applyCommand(_ cmd: GhostCommand) {
        if cmd.type == "quit" {
            NSApp.terminate(nil)
            return
        }
        let primaryH = primaryScreenHeight

        switch cmd.type {
        case "ghost":
            guard let id = cmd.id, let qx = cmd.x, let qy = cmd.y else { return }
            clearAllGhosts()
            // Convert Quartz global (qx, qy) -> AppKit global (qx, primaryH - qy)
            let globalPt = NSPoint(x: qx, y: primaryH - qy)
            let target = overlayWindows.first { $0.screen.frame.contains(globalPt) } ?? overlayWindows.first
            guard let item = target else { return }
            let localX = globalPt.x - item.screen.frame.origin.x
            let localY = globalPt.y - item.screen.frame.origin.y
            let bw = max(36, cmd.w ?? 88)
            let bh = max(26, cmd.h ?? 32)
            let rect = NSRect(x: localX - bw / 2.0, y: localY - bh / 2.0, width: bw, height: bh)
            item.canvas.activeGhost = .init(
                id: id,
                rect: rect,
                label: cmd.label ?? "下一步",
                confidence: cmd.confidence ?? 0.9,
                steps: cmd.steps ?? 1,
                tier: cmd.tier ?? "skill",
                createdAt: Date()
            )
            stateLock.lock()
            currentGhostId = id
            stateLock.unlock()
            item.canvas.needsDisplay = true

        case "accepted":
            if let qx = cmd.x, let qy = cmd.y {
                let globalPt = NSPoint(x: qx, y: primaryH - qy)
                if let item = overlayWindows.first(where: { $0.screen.frame.contains(globalPt) }) ?? overlayWindows.first {
                    let localPt = NSPoint(x: globalPt.x - item.screen.frame.origin.x, y: globalPt.y - item.screen.frame.origin.y)
                    item.canvas.pulses.append(.init(center: localPt, createdAt: Date()))
                    item.canvas.needsDisplay = true
                }
            }

        case "status":
            for item in overlayWindows {
                item.canvas.statusPill = cmd.label ?? ""
                item.canvas.needsDisplay = true
            }

        case "clear":
            clearAllGhosts()
            stateLock.lock()
            currentGhostId = nil
            stateLock.unlock()

        default:
            break
        }
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let ctrl = GhostTabController()
app.delegate = ctrl
app.run()
