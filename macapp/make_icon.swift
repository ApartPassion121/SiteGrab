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
                  color: CGColor(red: 0, green: 0.12, blue: 0.3, alpha: 0.30))
context.addPath(tilePath)
context.setFillColor(CGColor(red: 0.05, green: 0.38, blue: 0.80, alpha: 1))
context.fillPath()
context.restoreGState()

// Blue gradient face.
context.saveGState()
context.addPath(tilePath)
context.clip()
let faceColors = [
    CGColor(red: 0.34, green: 0.71, blue: 1.0, alpha: 1),
    CGColor(red: 0.08, green: 0.50, blue: 0.93, alpha: 1),
    CGColor(red: 0.0, green: 0.37, blue: 0.79, alpha: 1),
] as CFArray
let faceGradient = CGGradient(colorsSpace: colorSpace, colors: faceColors,
                              locations: [0.0, 0.52, 1.0])!
context.drawLinearGradient(faceGradient,
                           start: CGPoint(x: 220, y: 930),
                           end: CGPoint(x: 820, y: 100),
                           options: [.drawsBeforeStartLocation, .drawsAfterEndLocation])

// Gentle top sheen.
let sheenGradient = CGGradient(colorsSpace: colorSpace,
                               colors: [CGColor(red: 1, green: 1, blue: 1, alpha: 0.16),
                                        CGColor(red: 1, green: 1, blue: 1, alpha: 0.0)] as CFArray,
                               locations: [0.0, 1.0])!
context.drawLinearGradient(sheenGradient,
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
