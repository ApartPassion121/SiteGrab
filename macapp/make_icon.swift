import AppKit
import CoreGraphics
import Foundation
import ImageIO
import UniformTypeIdentifiers

let arguments = CommandLine.arguments
guard arguments.count == 2 else {
    fputs("Usage: make_icon OUTPUT.png\n", stderr)
    exit(2)
}
let outputPath = arguments[1]
let size = 1024
let space = CGColorSpace(name: CGColorSpace.sRGB)!
guard let context = CGContext(data: nil, width: size, height: size,
                              bitsPerComponent: 8, bytesPerRow: 0, space: space,
                              bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else {
    fputs("Cannot make the icon image.\n", stderr)
    exit(1)
}

let full = CGRect(x: 0, y: 0, width: size, height: size)
context.clear(full)
let tile = CGRect(x: 100, y: 100, width: 824, height: 824)
let tilePath = CGPath(roundedRect: tile, cornerWidth: 186, cornerHeight: 186, transform: nil)

// Soft shadow under the rounded tile.
context.saveGState()
context.setShadow(offset: CGSize(width: 0, height: -14), blur: 32,
                  color: CGColor(red: 0, green: 0.12, blue: 0.3, alpha: 0.30))
context.addPath(tilePath)
context.setFillColor(CGColor(red: 0.05, green: 0.38, blue: 0.80, alpha: 1))
context.fillPath()
context.restoreGState()

// Blue gradient face.
context.saveGState()
context.addPath(tilePath)
context.clip()
let colors = [
    CGColor(red: 0.34, green: 0.71, blue: 1.0, alpha: 1),
    CGColor(red: 0.08, green: 0.50, blue: 0.93, alpha: 1),
    CGColor(red: 0.0, green: 0.37, blue: 0.79, alpha: 1),
] as CFArray
let gradient = CGGradient(colorsSpace: space, colors: colors,
                          locations: [0.0, 0.52, 1.0])!
context.drawLinearGradient(gradient,
                           start: CGPoint(x: 220, y: 930),
                           end: CGPoint(x: 820, y: 100),
                           options: [.drawsBeforeStartLocation, .drawsAfterEndLocation])

// Gentle top sheen.
let sheen = CGGradient(colorsSpace: space,
                       colors: [CGColor(red: 1, green: 1, blue: 1, alpha: 0.16),
                                CGColor(red: 1, green: 1, blue: 1, alpha: 0.0)] as CFArray,
                       locations: [0.0, 1.0])!
context.drawLinearGradient(sheen,
                           start: CGPoint(x: 512, y: 924),
                           end: CGPoint(x: 512, y: 540),
                           options: [])
context.restoreGState()

// White download arrow with rounded ends.
context.saveGState()
context.setShadow(offset: CGSize(width: 0, height: -8), blur: 18,
                  color: CGColor(red: 0, green: 0.2, blue: 0.5, alpha: 0.28))
context.setStrokeColor(CGColor(red: 1, green: 1, blue: 1, alpha: 1))
context.setLineWidth(108)
context.setLineCap(.round)
context.setLineJoin(.round)
context.move(to: CGPoint(x: 512, y: 670))
context.addLine(to: CGPoint(x: 512, y: 472))
context.strokePath()
context.move(to: CGPoint(x: 356, y: 528))
context.addLine(to: CGPoint(x: 512, y: 372))
context.addLine(to: CGPoint(x: 668, y: 528))
context.strokePath()
context.restoreGState()

guard let image = context.makeImage() else {
    fputs("Cannot make the icon image.\n", stderr)
    exit(1)
}
let url = URL(fileURLWithPath: outputPath)
guard let destination = CGImageDestinationCreateWithURL(url as CFURL,
                                                        UTType.png.identifier as CFString,
                                                        1, nil) else {
    fputs("Cannot write the icon image.\n", stderr)
    exit(1)
}
CGImageDestinationAddImage(destination, image, nil)
if !CGImageDestinationFinalize(destination) {
    fputs("Cannot write the icon image.\n", stderr)
    exit(1)
}
