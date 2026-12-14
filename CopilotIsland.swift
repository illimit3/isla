import AppKit
import Foundation
import QuartzCore

struct IslandState: Codable {
    var id: String?
    var status: String        // "idle", "thinking", "notify", "action", "acting", "done"
    var pill_text: String?
    var title: String?
    var summary: String?
    var action_description: String?
    var can_act: Bool?
    var meta: String?
    var auto_expand: Bool?
}

class InteractiveNotchPanel: NSPanel {
    var allowKeyFocus = false
    override var canBecomeKey: Bool { allowKeyFocus }
    override var canBecomeMain: Bool { false }
}

/// Custom view rendering the authentic boring.notch / DynamicNotchKit concave-ear black notch shape.
class NotchContainerView: NSView {
    var onClick: (() -> Void)?
    private let shapeLayer = CAShapeLayer()
    private let borderLayer = CAShapeLayer()

    var topEarRadius: CGFloat = 10
    var bottomCornerRadius: CGFloat = 14

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        wantsLayer = true
        shapeLayer.fillColor = NSColor.black.cgColor
        borderLayer.fillColor = NSColor.clear.cgColor
        borderLayer.strokeColor = NSColor(white: 1.0, alpha: 0.12).cgColor
        borderLayer.lineWidth = 0.8
        layer?.addSublayer(shapeLayer)
        layer?.addSublayer(borderLayer)
    }

    required init?(coder: NSCoder) { fatalError() }

    override func layout() {
        super.layout()
        updateNotchPath()
    }

    func updateNotchPath() {
        let w = bounds.width
        let h = bounds.height
        let tr = min(topEarRadius, w * 0.15, h * 0.45)
        let br = min(bottomCornerRadius, (w - 2 * tr) * 0.45, h * 0.6)

        // AppKit coordinates: y = h is top edge (flush with screen top), y = 0 is bottom edge.
        let path = CGMutablePath()
        // Start at top-left outer tip (0, h)
        path.move(to: CGPoint(x: 0, y: h))
        // Concave left ear curving down-right into the body at (tr, h - tr)
        path.addQuadCurve(to: CGPoint(x: tr, y: h - tr), control: CGPoint(x: tr, y: h))
        // Down left side to bottom-left corner start
        path.addLine(to: CGPoint(x: tr, y: br))
        // Convex bottom-left corner
        path.addQuadCurve(to: CGPoint(x: tr + br, y: 0), control: CGPoint(x: tr, y: 0))
        // Bottom edge across
        path.addLine(to: CGPoint(x: w - tr - br, y: 0))
        // Convex bottom-right corner
        path.addQuadCurve(to: CGPoint(x: w - tr, y: br), control: CGPoint(x: w - tr, y: 0))
        // Up right side to right ear base
        path.addLine(to: CGPoint(x: w - tr, y: h - tr))
        // Concave right ear flaring outward to top-right outer tip (w, h)
        path.addQuadCurve(to: CGPoint(x: w, y: h), control: CGPoint(x: w - tr, y: h))
        path.closeSubpath()

        shapeLayer.frame = bounds
        shapeLayer.path = path
        borderLayer.frame = bounds
        borderLayer.path = path
    }

    override func mouseDown(with event: NSEvent) {
        onClick?()
    }
}

@MainActor
class NotchIslandController: NSObject, NSApplicationDelegate, NSTextFieldDelegate {
    private var panel: InteractiveNotchPanel!
    private var container: NotchContainerView!

    // Compact ear elements (flanking the physical camera notch)
    private var leftDot: NSView!
    private var leftEarLabel: NSTextField!
    private var rightEarLabel: NSTextField!

    // Expanded card elements (below the physical notch safe area)
    private var expandedDot: NSView!
    private var titleLabel: NSTextField!
    private var metaLabel: NSTextField!
    private var collapseButton: NSButton!
    private var summaryLabel: NSTextField!
    private var actionLabel: NSTextField!
    private var executeButton: NSButton!
    private var dismissButton: NSButton!
    private var inputField: NSTextField!
    private var sendButton: NSButton!

    private var isExpanded = false
    private var hasHardwareNotch = false
    private var notchWidth: CGFloat = 186
    private var notchHeight: CGFloat = 34
    private let earWidth: CGFloat = 72
    private let topEarRadiusCompact: CGFloat = 10
    private let topEarRadiusExpanded: CGFloat = 15

    private var currentState = IslandState(
        id: "init",
        status: "idle",
        pill_text: "守望中",
        title: "Qwen4 刘海助手已融合",
        summary: "已无缝贴合 Mac 顶部刘海。点击左右耳翼展开输入指令（附带当前屏幕），按 Esc 或「收起」缩回刘海。",
        action_description: nil,
        can_act: false,
        meta: "0 GPU",
        auto_expand: false
    )
    private var lastMtime: Date?
    private var collapseTimer: Timer?

    private let dataDir: URL = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent(".local/share/screen-copilot")
    private var stateFile: URL { dataDir.appendingPathComponent("island_state.json") }
    private var decisionFile: URL { dataDir.appendingPathComponent("island_decision.json") }
    private var promptFile: URL { dataDir.appendingPathComponent("island_prompt.json") }
    private var pidFile: URL { dataDir.appendingPathComponent("island.pid") }

    func applicationDidFinishLaunching(_ notification: Notification) {
        try? FileManager.default.createDirectory(at: dataDir, withIntermediateDirectories: true)
        try? "\(ProcessInfo.processInfo.processIdentifier)".write(to: pidFile, atomically: true, encoding: .utf8)

        detectNotchGeometry()
        setupPanel()
        applyState(currentState, animate: false)

        // Monitor Esc key when expanded so user can tuck the island back with 1 keypress
        NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] event in
            if event.keyCode == 53, self?.isExpanded == true {
                self?.collapseClicked()
                return nil
            }
            return event
        }

        Timer.scheduledTimer(withTimeInterval: 0.35, repeats: true) { [weak self] _ in
            Task { @MainActor in
                self?.pollStateFile()
            }
        }
    }

    func applicationWillTerminate(_ notification: Notification) {
        try? FileManager.default.removeItem(at: pidFile)
    }

    private func preferredScreen() -> NSScreen {
        // Prefer the built-in notched display if present, else main screen
        for s in NSScreen.screens {
            if s.safeAreaInsets.top > 0 {
                return s
            }
        }
        return NSScreen.main ?? NSScreen.screens.first!
    }

    private func detectNotchGeometry() {
        let screen = preferredScreen()
        let topInset = screen.safeAreaInsets.top
        if topInset > 0,
           let leftRect = screen.auxiliaryTopLeftArea,
           let rightRect = screen.auxiliaryTopRightArea {
            let gap = screen.frame.width - leftRect.width - rightRect.width
            if gap > 60 {
                hasHardwareNotch = true
                notchWidth = max(170, ceil(gap) + 6)
                notchHeight = max(32, ceil(topInset))
                return
            }
        }
        hasHardwareNotch = false
        notchWidth = 140
        notchHeight = 32
    }

    private func compactSize() -> NSSize {
        if hasHardwareNotch {
            // Left ear + physical camera notch + right ear + concave flare margins
            let w = notchWidth + earWidth * 2 + topEarRadiusCompact * 2
            return NSSize(width: w, height: notchHeight)
        } else {
            return NSSize(width: 244, height: 32)
        }
    }

    private func expandedSize(showAction: Bool) -> NSSize {
        let topBand = hasHardwareNotch ? notchHeight : 10
        let w = max(460, notchWidth + 240)
        let h: CGFloat = topBand + (showAction ? 202 : 164)
        return NSSize(width: w, height: h)
    }

    private func targetFrame(for size: NSSize) -> NSRect {
        let screen = preferredScreen()
        let sf = screen.frame
        let x = sf.midX - size.width / 2.0
        // Flush with the absolute top edge of the physical display (merges into the notch!)
        let y = sf.maxY - size.height
        return NSRect(x: x, y: y, width: size.width, height: size.height)
    }

    private func setupPanel() {
        let initSize = compactSize()
        let frame = targetFrame(for: initSize)
        panel = InteractiveNotchPanel(
            contentRect: frame,
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        // Sit above the macOS menu bar so it merges seamlessly with the black hardware notch
        panel.level = NSWindow.Level(rawValue: Int(CGWindowLevelForKey(.mainMenuWindow)) + 3)
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true

        container = NotchContainerView(frame: NSRect(origin: .zero, size: initSize))
        container.autoresizingMask = [.width, .height]
        container.onClick = { [weak self] in
            self?.handleContainerClick()
        }

        // Compact ear views
        leftDot = NSView(frame: NSRect(x: 0, y: 0, width: 9, height: 9))
        leftDot.wantsLayer = true
        leftDot.layer?.cornerRadius = 4.5
        leftDot.layer?.backgroundColor = NSColor.systemGreen.cgColor
        container.addSubview(leftDot)

        leftEarLabel = makeLabel(size: 12, weight: .semibold, color: NSColor(white: 0.95, alpha: 1.0))
        leftEarLabel.stringValue = "Qwen4"
        container.addSubview(leftEarLabel)

        rightEarLabel = makeLabel(size: 11.5, weight: .medium, color: NSColor(white: 0.78, alpha: 1.0))
        rightEarLabel.alignment = .right
        rightEarLabel.lineBreakMode = .byTruncatingTail
        container.addSubview(rightEarLabel)

        // Expanded card views
        expandedDot = NSView(frame: NSRect(x: 0, y: 0, width: 10, height: 10))
        expandedDot.wantsLayer = true
        expandedDot.layer?.cornerRadius = 5
        expandedDot.layer?.backgroundColor = NSColor.systemGreen.cgColor
        container.addSubview(expandedDot)

        titleLabel = makeLabel(size: 13.5, weight: .semibold, color: .white)
        titleLabel.lineBreakMode = .byTruncatingTail
        titleLabel.maximumNumberOfLines = 1
        container.addSubview(titleLabel)

        metaLabel = makeLabel(size: 11, weight: .regular, color: NSColor(white: 0.62, alpha: 1.0))
        metaLabel.alignment = .right
        container.addSubview(metaLabel)

        collapseButton = makePillButton(title: "收起", bg: NSColor(white: 1.0, alpha: 0.14), fg: NSColor(white: 0.88, alpha: 1.0))
        collapseButton.target = self
        collapseButton.action = #selector(collapseClicked)
        container.addSubview(collapseButton)

        summaryLabel = makeLabel(size: 12.5, weight: .regular, color: NSColor(white: 0.90, alpha: 1.0))
        summaryLabel.lineBreakMode = .byWordWrapping
        summaryLabel.maximumNumberOfLines = 4
        container.addSubview(summaryLabel)

        actionLabel = makeLabel(size: 11.5, weight: .medium, color: NSColor(calibratedRed: 0.45, green: 0.82, blue: 1.0, alpha: 1.0))
        actionLabel.lineBreakMode = .byTruncatingTail
        actionLabel.maximumNumberOfLines = 1
        container.addSubview(actionLabel)

        executeButton = makePillButton(title: "执行操作", bg: NSColor(calibratedRed: 0.14, green: 0.56, blue: 0.98, alpha: 1.0), fg: .white)
        executeButton.target = self
        executeButton.action = #selector(executeClicked)
        container.addSubview(executeButton)

        dismissButton = makePillButton(title: "忽略", bg: NSColor(white: 1.0, alpha: 0.14), fg: NSColor(white: 0.85, alpha: 1.0))
        dismissButton.target = self
        dismissButton.action = #selector(dismissClicked)
        container.addSubview(dismissButton)

        inputField = NSTextField(string: "")
        inputField.placeholderAttributedString = NSAttributedString(
            string: " 输入问题或指令（带当前屏幕），回车发送...",
            attributes: [
                .foregroundColor: NSColor(white: 0.65, alpha: 1.0),
                .font: NSFont.systemFont(ofSize: 12.5),
            ]
        )
        inputField.font = NSFont.systemFont(ofSize: 12.5)
        inputField.textColor = .white
        inputField.backgroundColor = NSColor(white: 1.0, alpha: 0.11)
        inputField.drawsBackground = true
        inputField.isBordered = false
        inputField.focusRingType = .none
        inputField.wantsLayer = true
        inputField.layer?.cornerRadius = 10
        inputField.layer?.borderWidth = 1.0
        inputField.layer?.borderColor = NSColor(white: 1.0, alpha: 0.18).cgColor
        inputField.delegate = self
        inputField.target = self
        inputField.action = #selector(sendPromptClicked)
        container.addSubview(inputField)

        sendButton = makePillButton(title: "发送", bg: NSColor(calibratedRed: 0.42, green: 0.36, blue: 0.96, alpha: 1.0), fg: .white)
        sendButton.target = self
        sendButton.action = #selector(sendPromptClicked)
        container.addSubview(sendButton)

        panel.contentView = container
        panel.orderFrontRegardless()
    }

    private func makeLabel(size: CGFloat, weight: NSFont.Weight, color: NSColor) -> NSTextField {
        let tf = NSTextField(labelWithString: "")
        tf.font = NSFont.systemFont(ofSize: size, weight: weight)
        tf.textColor = color
        tf.backgroundColor = .clear
        tf.isBordered = false
        tf.isEditable = false
        tf.isSelectable = false
        return tf
    }

    private func makePillButton(title: String, bg: NSColor, fg: NSColor) -> NSButton {
        let btn = NSButton(title: title, target: nil, action: nil)
        btn.isBordered = false
        btn.wantsLayer = true
        btn.layer?.backgroundColor = bg.cgColor
        btn.layer?.cornerRadius = 11
        btn.attributedTitle = NSAttributedString(
            string: title,
            attributes: [
                .foregroundColor: fg,
                .font: NSFont.systemFont(ofSize: 11.5, weight: .semibold),
            ]
        )
        return btn
    }

    private func dotColor(for status: String) -> NSColor {
        switch status {
        case "thinking": return NSColor.systemPurple
        case "notify": return NSColor.systemOrange
        case "action": return NSColor.systemYellow
        case "acting": return NSColor.systemTeal
        case "done": return NSColor.systemBlue
        default: return NSColor.systemGreen
        }
    }

    private func shortEarStatus(for state: IslandState) -> String {
        switch state.status {
        case "thinking": return "思考中"
        case "acting": return "CUA"
        case "action": return "待确认"
        case "notify": return "新建议"
        case "done": return "已完成"
        default:
            if let m = state.meta, m.contains("tok/s") {
                return m.replacingOccurrences(of: " tok/s", with: " t/s")
            }
            return "守望中"
        }
    }

    private func layoutSubviews(for size: NSSize, showAction: Bool) {
        let w = size.width
        let h = size.height

        if !isExpanded {
            container.topEarRadius = topEarRadiusCompact
            container.bottomCornerRadius = 14
            container.updateNotchPath()

            let pad = topEarRadiusCompact + 10
            leftDot.isHidden = false
            leftEarLabel.isHidden = false
            rightEarLabel.isHidden = false

            expandedDot.isHidden = true
            titleLabel.isHidden = true
            metaLabel.isHidden = true
            collapseButton.isHidden = true
            summaryLabel.isHidden = true
            actionLabel.isHidden = true
            executeButton.isHidden = true
            dismissButton.isHidden = true
            inputField.isHidden = true
            sendButton.isHidden = true

            leftDot.frame = NSRect(x: pad, y: (h - 9) / 2.0, width: 9, height: 9)
            leftEarLabel.frame = NSRect(x: pad + 14, y: (h - 16) / 2.0, width: 52, height: 16)
            rightEarLabel.frame = NSRect(x: w - pad - 60, y: (h - 16) / 2.0, width: 60, height: 16)
        } else {
            container.topEarRadius = topEarRadiusExpanded
            container.bottomCornerRadius = 24
            container.updateNotchPath()

            leftDot.isHidden = true
            leftEarLabel.isHidden = true
            rightEarLabel.isHidden = true

            expandedDot.isHidden = false
            titleLabel.isHidden = false
            metaLabel.isHidden = false
            collapseButton.isHidden = false
            summaryLabel.isHidden = false
            inputField.isHidden = false
            sendButton.isHidden = false

            let sidePad = topEarRadiusExpanded + 14
            // Keep content cleanly below the physical camera notch band
            let contentTop = h - (hasHardwareNotch ? notchHeight + 4 : 12)

            expandedDot.frame = NSRect(x: sidePad, y: contentTop - 16, width: 10, height: 10)
            titleLabel.frame = NSRect(x: sidePad + 18, y: contentTop - 21, width: w - sidePad * 2 - 140, height: 20)
            metaLabel.frame = NSRect(x: w - sidePad - 118, y: contentTop - 20, width: 70, height: 16)
            collapseButton.frame = NSRect(x: w - sidePad - 42, y: contentTop - 22, width: 42, height: 22)

            inputField.frame = NSRect(x: sidePad, y: 14, width: w - sidePad * 2 - 60, height: 28)
            sendButton.frame = NSRect(x: w - sidePad - 52, y: 15, width: 52, height: 26)

            if showAction {
                summaryLabel.frame = NSRect(x: sidePad, y: 102, width: w - sidePad * 2, height: max(40, contentTop - 130))
                actionLabel.isHidden = false
                executeButton.isHidden = false
                dismissButton.isHidden = false
                actionLabel.frame = NSRect(x: sidePad, y: 78, width: w - sidePad * 2, height: 18)
                executeButton.frame = NSRect(x: sidePad, y: 48, width: 84, height: 24)
                dismissButton.frame = NSRect(x: sidePad + 92, y: 48, width: 60, height: 24)
            } else {
                summaryLabel.frame = NSRect(x: sidePad, y: 50, width: w - sidePad * 2, height: max(50, contentTop - 78))
                actionLabel.isHidden = true
                executeButton.isHidden = true
                dismissButton.isHidden = true
            }
        }
    }

    private func applyState(_ state: IslandState, animate: Bool) {
        currentState = state
        let c = dotColor(for: state.status).cgColor
        leftDot.layer?.backgroundColor = c
        expandedDot.layer?.backgroundColor = c

        rightEarLabel.stringValue = shortEarStatus(for: state)
        titleLabel.stringValue = state.title ?? "Qwen4 桌面助手"
        metaLabel.stringValue = state.meta ?? ""
        summaryLabel.stringValue = state.summary ?? ""
        if let act = state.action_description, !act.isEmpty {
            actionLabel.stringValue = "⚡ 建议动作：\(act)"
        } else {
            actionLabel.stringValue = ""
        }

        let showAction = (state.can_act == true) && (state.status == "action")
        if state.auto_expand == true || showAction {
            isExpanded = true
        }

        resizePanel(showAction: showAction, animate: animate)

        collapseTimer?.invalidate()
        let userTyping = !inputField.stringValue.isEmpty
        if isExpanded && !showAction && !userTyping && (state.status == "notify" || state.status == "done") {
            collapseTimer = Timer.scheduledTimer(withTimeInterval: 14.0, repeats: false) { [weak self] _ in
                Task { @MainActor in
                    guard let self = self, self.inputField.stringValue.isEmpty else { return }
                    self.isExpanded = false
                    self.panel.allowKeyFocus = false
                    self.resizePanel(showAction: false, animate: true)
                }
            }
        }
    }

    private func resizePanel(showAction: Bool, animate: Bool) {
        let size = isExpanded ? expandedSize(showAction: showAction) : compactSize()
        let nextFrame = targetFrame(for: size)
        if animate {
            NSAnimationContext.runAnimationGroup { ctx in
                ctx.duration = 0.24
                ctx.timingFunction = CAMediaTimingFunction(controlPoints: 0.22, 1.0, 0.36, 1.0)
                panel.animator().setFrame(nextFrame, display: true)
            } completionHandler: { [weak self] in
                Task { @MainActor in
                    self?.layoutSubviews(for: size, showAction: showAction)
                }
            }
            layoutSubviews(for: size, showAction: showAction)
        } else {
            panel.setFrame(nextFrame, display: true)
            layoutSubviews(for: size, showAction: showAction)
        }
    }

    private func handleContainerClick() {
        if !isExpanded {
            isExpanded = true
            panel.allowKeyFocus = true
            let showAction = (currentState.can_act == true) && (currentState.status == "action")
            resizePanel(showAction: showAction, animate: true)
            NSApp.activate(ignoringOtherApps: true)
            panel.makeKeyAndOrderFront(nil)
            panel.makeFirstResponder(inputField)
        } else {
            panel.allowKeyFocus = true
            NSApp.activate(ignoringOtherApps: true)
            panel.makeKeyAndOrderFront(nil)
            panel.makeFirstResponder(inputField)
        }
    }

    @objc private func collapseClicked() {
        collapseTimer?.invalidate()
        isExpanded = false
        panel.allowKeyFocus = false
        panel.resignKey()
        resizePanel(showAction: false, animate: true)
    }

    @objc private func sendPromptClicked() {
        let text = inputField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }
        collapseTimer?.invalidate()
        inputField.stringValue = ""

        let pid = "prompt_\(Int(Date().timeIntervalSince1970 * 1000))"
        let payload: [String: String] = ["id": pid, "prompt": text]
        if let data = try? JSONSerialization.data(withJSONObject: payload) {
            try? data.write(to: promptFile, options: .atomic)
        }

        currentState.status = "thinking"
        currentState.can_act = false
        currentState.title = "指令：\(text)"
        currentState.summary = "正在处理指令并调用本地 Qwen4-35B-A3B..."
        currentState.meta = "立即响应"
        applyState(currentState, animate: true)
    }

    @objc private func executeClicked() {
        writeDecision("execute")
        currentState.status = "acting"
        currentState.can_act = false
        currentState.title = "正在执行操作..."
        applyState(currentState, animate: true)
    }

    @objc private func dismissClicked() {
        writeDecision("dismiss")
        currentState.status = "idle"
        currentState.can_act = false
        isExpanded = false
        panel.allowKeyFocus = false
        resizePanel(showAction: false, animate: true)
    }

    private func writeDecision(_ decision: String) {
        let payload: [String: String] = [
            "id": currentState.id ?? "",
            "decision": decision,
        ]
        if let data = try? JSONSerialization.data(withJSONObject: payload) {
            try? data.write(to: decisionFile, options: .atomic)
        }
    }

    private func pollStateFile() {
        guard let attrs = try? FileManager.default.attributesOfItem(atPath: stateFile.path),
              let mtime = attrs[.modificationDate] as? Date else {
            return
        }
        if lastMtime == mtime { return }
        lastMtime = mtime
        guard let data = try? Data(contentsOf: stateFile),
              let decoded = try? JSONDecoder().decode(IslandState.self, from: data) else {
            return
        }
        applyState(decoded, animate: true)
    }
}

MainActor.assumeIsolated {
    let app = NSApplication.shared
    app.setActivationPolicy(.accessory)
    let controller = NotchIslandController()
    app.delegate = controller
    app.run()
}
