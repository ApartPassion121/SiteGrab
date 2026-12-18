import CoreGraphics
import Darwin
import Foundation
import ImageIO
import UniformTypeIdentifiers

func fail(_ message: String) -> Never {
    fputs(message, stderr)
    exit(1)
}

let commandLineArguments = CommandLine.arguments
guard commandLineArguments.count == 2 else {
    fputs("Usage: make_icon OUTPUT.png\n", stderr)
    exit(2)
}
let outputPath = commandLineArguments[1]
let iconSize = 1024
let colorSpace = CGColorSpace(name: CGColorSpace.sRGB)!
guard let context = CGContext(data: nil, width: iconSize, height: iconSize,
                              bitsPerComponent: 8, bytesPerRow: 0, space: colorSpace,
                              bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else {
    fail("Cannot make the icon image.\n")
}

let canvasRect = CGRect(x: 0, y: 0, width: iconSize, height: iconSize)
context.clear(canvasRect)
let tileRect = CGRect(x: 100, y: 100, width: 824, height: 824)
let tilePath = CGPath(roundedRect: tileRect, cornerWidth: 186, cornerHeight: 186, transform: nil)

// Soft shadow under the rounded tile.
context.saveGState()
context.setShadow(offset: CGSize(width: 0, height: -14), blur: 32,
                  color: CGColor(red: 0.02, green: 0.11, blue: 0.08, alpha: 0.32))
context.addPath(tilePath)
context.setFillColor(CGColor(red: 0.11, green: 0.35, blue: 0.27, alpha: 1))
context.fillPath()
context.restoreGState()

// Deep bookbinding-green face.
context.saveGState()
context.addPath(tilePath)
context.clip()
let faceColors = [
    CGColor(red: 0.24, green: 0.54, blue: 0.42, alpha: 1),
    CGColor(red: 0.14, green: 0.40, blue: 0.31, alpha: 1),
    CGColor(red: 0.075, green: 0.24, blue: 0.185, alpha: 1),
] as CFArray
let faceGradient = CGGradient(colorsSpace: colorSpace, colors: faceColors,
                              locations: [0.0, 0.52, 1.0])!
context.drawLinearGradient(faceGradient,
                           start: CGPoint(x: 220, y: 930),
                           end: CGPoint(x: 820, y: 100),
                           options: [.drawsBeforeStartLocation, .drawsAfterEndLocation])

// Gentle top sheen.
let sheenGradient = CGGradient(colorsSpace: colorSpace,
                               colors: [CGColor(red: 1, green: 0.98, blue: 0.90, alpha: 0.16),
                                        CGColor(red: 1, green: 1, blue: 1, alpha: 0.0)] as CFArray,
                               locations: [0.0, 1.0])!
context.drawLinearGradient(sheenGradient,
                           start: CGPoint(x: 512, y: 924),
                           end: CGPoint(x: 512, y: 560),
                           options: [])
context.restoreGState()

// Quiet inner rim.
context.saveGState()
let rimPath = CGPath(roundedRect: tileRect.insetBy(dx: 7, dy: 7),
                     cornerWidth: 179, cornerHeight: 179, transform: nil)
context.addPath(rimPath)
context.setStrokeColor(CGColor(red: 1, green: 0.98, blue: 0.92, alpha: 0.12))
context.setLineWidth(4)
context.strokePath()
context.restoreGState()

// Saved page sheet with a soft shadow.
let pageRect = CGRect(x: 282, y: 208, width: 460, height: 608)
let pagePath = CGPath(roundedRect: pageRect, cornerWidth: 42, cornerHeight: 42,
                      transform: nil)
context.saveGState()
context.setShadow(offset: CGSize(width: 0, height: -12), blur: 30,
                  color: CGColor(red: 0.025, green: 0.10, blue: 0.075, alpha: 0.36))
context.addPath(pagePath)
context.setFillColor(CGColor(red: 0.985, green: 0.975, blue: 0.93, alpha: 1))
context.fillPath()
context.restoreGState()

// Folded top-right corner.
context.saveGState()
let foldPath = CGMutablePath()
foldPath.move(to: CGPoint(x: 742, y: 816))
foldPath.addLine(to: CGPoint(x: 742, y: 700))
foldPath.addLine(to: CGPoint(x: 626, y: 816))
foldPath.closeSubpath()
context.addPath(foldPath)
context.setFillColor(CGColor(red: 0.89, green: 0.87, blue: 0.80, alpha: 1))
context.fillPath()
context.restoreGState()

context.saveGState()
context.move(to: CGPoint(x: 626, y: 816))
context.addLine(to: CGPoint(x: 742, y: 700))
context.setStrokeColor(CGColor(red: 0.15, green: 0.22, blue: 0.18, alpha: 0.18))
context.setLineWidth(5)
context.strokePath()
context.restoreGState()

// Downward save arrow on the page.
context.saveGState()
context.setShadow(offset: CGSize(width: 0, height: -6), blur: 14,
                  color: CGColor(red: 0.05, green: 0.25, blue: 0.19, alpha: 0.18))
context.setStrokeColor(CGColor(red: 0.11, green: 0.35, blue: 0.27, alpha: 1))
context.setLineWidth(72)
context.setLineCap(.round)
context.setLineJoin(.round)
context.move(to: CGPoint(x: 512, y: 690))
context.addLine(to: CGPoint(x: 512, y: 430))
context.strokePath()
context.move(to: CGPoint(x: 398, y: 544))
context.addLine(to: CGPoint(x: 512, y: 430))
context.addLine(to: CGPoint(x: 626, y: 544))
context.strokePath()
context.restoreGState()

guard let image = context.makeImage() else {
    fail("Cannot make the icon image.\n")
}
let outputURL = URL(fileURLWithPath: outputPath)
guard let destination = CGImageDestinationCreateWithURL(outputURL as CFURL,
                                                        UTType.png.identifier as CFString,
                                                        1, nil) else {
    fail("Cannot write the icon image.\n")
}
CGImageDestinationAddImage(destination, image, nil)
if !CGImageDestinationFinalize(destination) {
    fail("Cannot write the icon image.\n")
}
