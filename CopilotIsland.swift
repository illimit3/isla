import AppKit
import Foundation
import QuartzCore

struct IslandState: Codable {
    var id: String?
    var status: String        // "idle", "thinking", "notify", "action", "acting", "done", "radar"
    var pill_text: String?
    var title: String?
    var summary: String?
    var action_description: String?
    var can_act: Bool?
    var meta: String?
    var auto_expand: Bool?
    var airdrop_file: String?
    var sync_text: String?
}

class InteractiveNotchPanel: NSPanel {
    var allowKeyFocus = false
    override var canBecomeKey: Bool { allowKeyFocus }
    override var canBecomeMain: Bool { false }
}

/// Borderless NSTextFieldCell that vertically centers text, placeholder, and cursor with clean horizontal inset.
class VerticallyCenteredTextFieldCell: NSTextFieldCell {
    var horizontalPadding: CGFloat = 10

    private func centeredRect(for rect: NSRect) -> NSRect {
        let inset = rect.insetBy(dx: horizontalPadding, dy: 0)
        let font = self.font ?? NSFont.systemFont(ofSize: 12.5)
        let lineHeight = ceil(font.ascender - font.descender + font.leading)
        let dy = max(0, floor((inset.height - lineHeight) / 2.0))
        return NSRect(x: inset.origin.x, y: inset.origin.y + dy, width: inset.width, height: lineHeight + 2)
    }

    override func drawingRect(forBounds rect: NSRect) -> NSRect {
        return centeredRect(for: super.drawingRect(forBounds: rect))
    }

    override func titleRect(forBounds rect: NSRect) -> NSRect {
        return centeredRect(for: rect)
    }

    override func edit(withFrame rect: NSRect, in controlView: NSView, editor textObj: NSText, delegate: Any?, event: NSEvent?) {
        super.edit(withFrame: centeredRect(for: rect), in: controlView, editor: textObj, delegate: delegate, event: event)
    }

    override func select(withFrame rect: NSRect, in controlView: NSView, editor textObj: NSText, delegate: Any?, start selStart: Int, length selLength: Int) {
        super.select(withFrame: centeredRect(for: rect), in: controlView, editor: textObj, delegate: delegate, start: selStart, length: selLength)
    }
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
    private var airdropButton: NSButton!
    private var syncPhoneButton: NSButton!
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
    private let idleEarWidth: CGFloat = 20
    private let activeEarWidth: CGFloat = 38
    private let topEarRadiusCompact: CGFloat = 8
    private let topEarRadiusExpanded: CGFloat = 15

    private var currentState = IslandState(
        id: "init",
        status: "idle",
        pill_text: "守望中",
        title: "Isla 已就绪",
        summary: "已无缝贴合顶部刘海。点击展开输入指令、一键隔空投送截图或同步到 iPhone。",
        action_description: nil,
        can_act: false,
        meta: "0 GPU",
        auto_expand: false,
        airdrop_file: nil,
        sync_text: nil
    )
    private var lastMtime: Date?
    private var collapseTimer: Timer?

    private let dataDir: URL = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent(".local/share/screen-copilot")
    private var stateFile: URL { dataDir.appendingPathComponent("island_state.json") }
    private var decisionFile: URL { dataDir.appendingPathComponent("island_decision.json") }
    private var promptFile: URL { dataDir.appendingPathComponent("island_prompt.json") }
    private var iphoneActionFile: URL { dataDir.appendingPathComponent("island_iphone_action.json") }
    private var latestCaptureFile: URL { dataDir.appendingPathComponent("latest_capture.png") }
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

    private func isCompactActive() -> Bool {
        return currentState.status != "idle"
    }

    private func compactSize() -> NSSize {
        if hasHardwareNotch {
            let ew = isCompactActive() ? activeEarWidth : idleEarWidth
            let w = notchWidth + ew * 2 + topEarRadiusCompact * 2
            return NSSize(width: w, height: notchHeight)
        } else {
            return NSSize(width: isCompactActive() ? 156 : 112, height: 30)
        }
    }

    private func summaryHeight(forWidth width: CGFloat) -> CGFloat {
        let text = (currentState.summary ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        if text.isEmpty { return 18 }
        let font = NSFont.systemFont(ofSize: 12.5, weight: .regular)
        let rect = (text as NSString).boundingRect(
            with: NSSize(width: max(120, width), height: 220),
            options: [.usesLineFragmentOrigin, .usesFontLeading],
            attributes: [.font: font]
        )
        return min(104, max(20, ceil(rect.height) + 4))
    }

    private func expandedSize(showAction: Bool) -> NSSize {
        let topBand = hasHardwareNotch ? notchHeight : 10
        let w = max(470, notchWidth + 250)
        let sidePad = topEarRadiusExpanded + 14
        let textH = summaryHeight(forWidth: w - sidePad * 2)
        // Compact adaptive height: header(26) + gap(8) + textH + action(24 if shown) + phoneBar(26) + input(30) + bottom(14) + gaps(18)
        let bodyH: CGFloat = 26 + 8 + textH + (showAction ? 26 : 0) + 10 + 22 + 10 + 30 + 14
        return NSSize(width: w, height: topBand + bodyH)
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

        airdropButton = makePillButton(title: "AirDrop", bg: NSColor(calibratedRed: 0.12, green: 0.48, blue: 0.92, alpha: 0.28), fg: NSColor(calibratedRed: 0.56, green: 0.84, blue: 1.0, alpha: 1.0))
        airdropButton.target = self
        airdropButton.action = #selector(airdropClicked)
        container.addSubview(airdropButton)

        syncPhoneButton = makePillButton(title: "存到 iPhone", bg: NSColor(calibratedRed: 0.20, green: 0.72, blue: 0.45, alpha: 0.26), fg: NSColor(calibratedRed: 0.58, green: 0.95, blue: 0.72, alpha: 1.0))
        syncPhoneButton.target = self
        syncPhoneButton.action = #selector(syncPhoneClicked)
        container.addSubview(syncPhoneButton)

        summaryLabel = makeLabel(size: 12.5, weight: .regular, color: NSColor(white: 0.90, alpha: 1.0))
        summaryLabel.lineBreakMode = .byWordWrapping
        summaryLabel.maximumNumberOfLines = 6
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
        let centeredCell = VerticallyCenteredTextFieldCell(textCell: "")
        centeredCell.isEditable = true
        centeredCell.isSelectable = true
        centeredCell.isScrollable = true
        centeredCell.wraps = false
        centeredCell.lineBreakMode = .byClipping
        centeredCell.focusRingType = .none
        inputField.cell = centeredCell
        inputField.placeholderAttributedString = NSAttributedString(
            string: "输入问题或指令（带当前屏幕），回车发送...",
            attributes: [
                .foregroundColor: NSColor(white: 0.62, alpha: 1.0),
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
        case "radar": return NSColor.systemMint
        case "action": return NSColor.systemYellow
        case "acting": return NSColor.systemTeal
        case "done": return NSColor.systemBlue
        default: return NSColor.systemGreen
        }
    }

    private func shortEarStatus(for state: IslandState) -> String {
        switch state.status {
        case "thinking": return "思考"
        case "acting": return "执行"
        case "action": return "待定"
        case "radar": return "雷达"
        case "notify": return "新机"
        case "done": return "完成"
        default: return "✦"
        }
    }

    private func layoutSubviews(for size: NSSize, showAction: Bool) {
        let w = size.width
        let h = size.height

        if !isExpanded {
            container.topEarRadius = topEarRadiusCompact
            container.bottomCornerRadius = 12
            container.updateNotchPath()

            let pad = topEarRadiusCompact + 7
            let active = isCompactActive()
            leftDot.isHidden = false
            leftEarLabel.isHidden = true
            rightEarLabel.isHidden = false

            expandedDot.isHidden = true
            titleLabel.isHidden = true
            metaLabel.isHidden = true
            collapseButton.isHidden = true
            airdropButton.isHidden = true
            syncPhoneButton.isHidden = true
            summaryLabel.isHidden = true
            actionLabel.isHidden = true
            executeButton.isHidden = true
            dismissButton.isHidden = true
            inputField.isHidden = true
            sendButton.isHidden = true

            leftDot.frame = NSRect(x: pad, y: (h - 8) / 2.0, width: 8, height: 8)
            let rw: CGFloat = active ? 30 : 14
            rightEarLabel.font = NSFont.systemFont(ofSize: active ? 10.5 : 10, weight: .medium)
            rightEarLabel.frame = NSRect(x: w - pad - rw, y: (h - 14) / 2.0, width: rw, height: 14)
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
            airdropButton.isHidden = false
            syncPhoneButton.isHidden = false
            summaryLabel.isHidden = false
            inputField.isHidden = false
            sendButton.isHidden = false

            let sidePad = topEarRadiusExpanded + 14
            // Keep content cleanly below the physical camera notch band
            let contentTop = h - (hasHardwareNotch ? notchHeight + 4 : 12)
            let contentW = w - sidePad * 2
            let textH = summaryHeight(forWidth: contentW)

            expandedDot.frame = NSRect(x: sidePad, y: contentTop - 16, width: 10, height: 10)
            titleLabel.frame = NSRect(x: sidePad + 18, y: contentTop - 21, width: contentW - 140, height: 20)
            metaLabel.frame = NSRect(x: w - sidePad - 118, y: contentTop - 20, width: 70, height: 16)
            collapseButton.frame = NSRect(x: w - sidePad - 42, y: contentTop - 22, width: 42, height: 22)

            inputField.frame = NSRect(x: sidePad, y: 14, width: contentW - 60, height: 30)
            sendButton.frame = NSRect(x: w - sidePad - 52, y: 16, width: 52, height: 26)

            // iPhone Continuity quick actions bar just above inputField
            let phoneBarY: CGFloat = 54
            airdropButton.frame = NSRect(x: w - sidePad - 154, y: phoneBarY, width: 66, height: 22)
            syncPhoneButton.frame = NSRect(x: w - sidePad - 82, y: phoneBarY, width: 82, height: 22)

            let summaryTop = contentTop - 32
            if showAction {
                actionLabel.isHidden = false
                executeButton.isHidden = false
                dismissButton.isHidden = false
                actionLabel.frame = NSRect(x: sidePad, y: phoneBarY + 28, width: contentW, height: 18)
                executeButton.frame = NSRect(x: sidePad, y: phoneBarY, width: 78, height: 22)
                dismissButton.frame = NSRect(x: sidePad + 84, y: phoneBarY, width: 52, height: 22)
                summaryLabel.frame = NSRect(x: sidePad, y: summaryTop - textH, width: contentW, height: textH)
            } else {
                summaryLabel.frame = NSRect(x: sidePad, y: summaryTop - textH, width: contentW, height: textH)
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
        if isExpanded && !showAction && !userTyping && (state.status == "notify" || state.status == "done" || state.status == "radar") {
            collapseTimer = Timer.scheduledTimer(withTimeInterval: 16.0, repeats: false) { [weak self] _ in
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

    @objc private func airdropClicked() {
        var items: [Any] = []
        if let path = currentState.airdrop_file, !path.isEmpty, FileManager.default.fileExists(atPath: path) {
            items.append(URL(fileURLWithPath: path))
        } else if FileManager.default.fileExists(atPath: latestCaptureFile.path) {
            items.append(latestCaptureFile)
        } else {
            let text = "\(currentState.title ?? "Isla")\n\(currentState.summary ?? "")"
            items.append(text)
        }
        if let service = NSSharingService(named: .sendViaAirDrop) {
            NSApp.activate(ignoringOtherApps: true)
            service.perform(withItems: items)
            metaLabel.stringValue = "AirDrop..."
        } else {
            metaLabel.stringValue = "AirDrop 不可用"
        }
    }

    @objc private func syncPhoneClicked() {
        let title = currentState.title ?? "Isla 速记"
        let body = currentState.sync_text ?? currentState.summary ?? ""
        // 1. Immediate Universal Clipboard (syncs to iPhone automatically)
        let pb = NSPasteboard.general
        pb.clearContents()
        pb.setString("\(title)\n\n\(body)", forType: .string)

        // 2. Signal Python watcher to save into iCloud Notes ("Isla 雷达")
        let payload: [String: String] = [
            "id": "sync_\(Int(Date().timeIntervalSince1970 * 1000))",
            "action": "sync_note",
            "title": title,
            "body": body,
            "file": currentState.airdrop_file ?? "",
        ]
        if let data = try? JSONSerialization.data(withJSONObject: payload) {
            try? data.write(to: iphoneActionFile, options: .atomic)
        }
        metaLabel.stringValue = "已同步 iPhone ✓"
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
