import AppKit

final class ToolbarController: NSObject, NSToolbarDelegate {
    private static let startItem = NSToolbarItem.Identifier("SiteGrabStart")
    private static let stopItem = NSToolbarItem.Identifier("SiteGrabStop")

    private let onStart: () -> Void
    private let onStop: () -> Void
    private var startButton: NSButton?
    private var stopButton: NSButton?

    init(onStart: @escaping () -> Void, onStop: @escaping () -> Void) {
        self.onStart = onStart
        self.onStop = onStop
        super.init()
    }

    func makeToolbar() -> NSToolbar {
        let toolbar = NSToolbar(identifier: "SiteGrabToolbar")
        toolbar.delegate = self
        toolbar.displayMode = .iconOnly
        toolbar.allowsUserCustomization = false
        toolbar.autosavesConfiguration = false
        return toolbar
    }

    func setControlsEnabled(start: Bool, stop: Bool) {
        startButton?.isEnabled = start
        stopButton?.isEnabled = stop
    }

    func toolbarAllowedItemIdentifiers(_ toolbar: NSToolbar) -> [NSToolbarItem.Identifier] {
        return [Self.startItem, Self.stopItem, .flexibleSpace]
    }

    func toolbarDefaultItemIdentifiers(_ toolbar: NSToolbar) -> [NSToolbarItem.Identifier] {
        return [Self.startItem, Self.stopItem, .flexibleSpace]
    }

    func toolbar(_ toolbar: NSToolbar,
                 itemForItemIdentifier itemIdentifier: NSToolbarItem.Identifier,
                 willBeInsertedIntoToolbar flag: Bool) -> NSToolbarItem? {
        switch itemIdentifier {
        case Self.startItem:
            let item = NSToolbarItem(itemIdentifier: itemIdentifier)
            let button = makeToolbarButton(title: "Start", symbol: "play.fill",
                                           tooltip: "Start SiteGrab",
                                           action: #selector(startPressed))
            startButton = button
            item.view = button
            item.label = "Start"
            item.paletteLabel = "Start SiteGrab"
            item.toolTip = "Start SiteGrab"
            return item
        case Self.stopItem:
            let item = NSToolbarItem(itemIdentifier: itemIdentifier)
            let button = makeToolbarButton(title: "Stop", symbol: "stop.fill",
                                           tooltip: "Stop SiteGrab, its downloads and local servers",
                                           action: #selector(stopPressed))
            stopButton = button
            item.view = button
            item.label = "Stop"
            item.paletteLabel = "Stop SiteGrab"
            item.toolTip = "Stop SiteGrab, its downloads and local servers"
            return item
        default:
            return nil
        }
    }

    private func makeToolbarButton(title: String, symbol: String, tooltip: String,
                                   action: Selector) -> NSButton {
        let button = NSButton(title: title, target: self, action: action)
        button.bezelStyle = .texturedRounded
        let configuration = NSImage.SymbolConfiguration(pointSize: 12, weight: .semibold)
        button.image = NSImage(systemSymbolName: symbol, accessibilityDescription: tooltip)?
            .withSymbolConfiguration(configuration)
        button.imagePosition = .imageLeading
        button.imageHugsTitle = true
        button.imageScaling = .scaleProportionallyDown
        button.font = NSFont.systemFont(ofSize: 13, weight: .medium)
        button.toolTip = tooltip
        button.setAccessibilityLabel(tooltip)
        return button
    }

    @objc private func startPressed() {
        onStart()
    }

    @objc private func stopPressed() {
        onStop()
    }
}
