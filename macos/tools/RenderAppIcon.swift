import CoreGraphics
import Foundation
import ImageIO
import UniformTypeIdentifiers

func fail(_ message: String) -> Never {
    FileHandle.standardError.write(Data("\(message)\n".utf8))
    exit(1)
}

let arguments = CommandLine.arguments
guard arguments.count == 2 else { fail("Usage: RenderAppIcon.swift output.png") }
let outputURL = URL(fileURLWithPath: arguments[1]) as CFURL

let size = 1024
let canvas = CGFloat(size)
let tile = CGRect(x: 84, y: 84, width: 856, height: 856)

guard let colorSpace = CGColorSpace(name: CGColorSpace.sRGB),
      let ctx = CGContext(
        data: nil,
        width: size,
        height: size,
        bitsPerComponent: 8,
        bytesPerRow: 0,
        space: colorSpace,
        bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
      )
else {
    fail("Could not create the icon graphics context.")
}

ctx.interpolationQuality = .high
ctx.setAllowsAntialiasing(true)
ctx.setShouldAntialias(true)

let tilePath = CGPath(roundedRect: tile, cornerWidth: 192, cornerHeight: 192, transform: nil)
ctx.saveGState()
ctx.setShadow(offset: CGSize(width: 0, height: -18), blur: 34, color: CGColor(gray: 0.0, alpha: 0.34))
ctx.addPath(tilePath)
ctx.setFillColor(CGColor(red: 0.08, green: 0.28, blue: 0.56, alpha: 1.0))
ctx.fillPath()
ctx.restoreGState()

ctx.saveGState()
ctx.addPath(tilePath)
ctx.clip()

// Vibrant Pokémon GO sky-azure -> map-teal -> emerald gradient background.
let bgColors = [
    CGColor(red: 0.08, green: 0.34, blue: 0.76, alpha: 1.0),
    CGColor(red: 0.09, green: 0.58, blue: 0.72, alpha: 1.0),
    CGColor(red: 0.14, green: 0.80, blue: 0.62, alpha: 1.0),
] as CFArray
if let bgGradient = CGGradient(colorsSpace: colorSpace, colors: bgColors, locations: [0.0, 0.52, 1.0]) {
    ctx.drawLinearGradient(
        bgGradient,
        start: CGPoint(x: tile.minX, y: tile.maxY),
        end: CGPoint(x: tile.maxX, y: tile.minY),
        options: []
    )
}

// Warm golden-sun radial highlight at top-left.
let glowColors = [
    CGColor(red: 1.0, green: 0.94, blue: 0.65, alpha: 0.30),
    CGColor(red: 1.0, green: 0.94, blue: 0.65, alpha: 0.0),
] as CFArray
if let glow = CGGradient(colorsSpace: colorSpace, colors: glowColors, locations: [0.0, 1.0]) {
    ctx.drawRadialGradient(
        glow,
        startCenter: CGPoint(x: tile.minX + 210, y: tile.maxY - 140),
        startRadius: 20,
        endCenter: CGPoint(x: tile.minX + 210, y: tile.maxY - 140),
        endRadius: 480,
        options: []
    )
}

let center = CGPoint(x: canvas * 0.5, y: canvas * 0.5)

// Concentric PokéStop radar rings.
ctx.setStrokeColor(CGColor(red: 1.0, green: 1.0, blue: 1.0, alpha: 0.22))
ctx.setLineWidth(10)
ctx.strokeEllipse(in: CGRect(x: center.x - 360, y: center.y - 360, width: 720, height: 720))
ctx.setStrokeColor(CGColor(red: 1.0, green: 0.90, blue: 0.45, alpha: 0.45))
ctx.setLineWidth(12)
ctx.strokeEllipse(in: CGRect(x: center.x - 305, y: center.y - 305, width: 610, height: 610))

// Fleet device nodes around the golden ring.
let nodeSpecs: [(CGFloat, CGColor)] = [
    (.pi * 0.20, CGColor(red: 0.98, green: 0.78, blue: 0.16, alpha: 1.0)),
    (.pi * 0.80, CGColor(red: 0.44, green: 0.98, blue: 0.78, alpha: 1.0)),
    (.pi * 1.20, CGColor(red: 0.46, green: 0.84, blue: 1.00, alpha: 1.0)),
    (.pi * 1.80, CGColor(red: 1.00, green: 0.46, blue: 0.62, alpha: 1.0)),
]
for (angle, dotColor) in nodeSpecs {
    let nx = center.x + cos(angle) * 305
    let ny = center.y + sin(angle) * 305
    ctx.setFillColor(CGColor(red: 0.08, green: 0.15, blue: 0.24, alpha: 0.95))
    ctx.fillEllipse(in: CGRect(x: nx - 34, y: ny - 34, width: 68, height: 68))
    ctx.setFillColor(dotColor)
    ctx.fillEllipse(in: CGRect(x: nx - 20, y: ny - 20, width: 40, height: 40))
}

// Vibrant glossy Pokéball emblem.
let radius: CGFloat = 232
let ballRect = CGRect(x: center.x - radius, y: center.y - radius, width: radius * 2, height: radius * 2)

ctx.saveGState()
ctx.setShadow(offset: CGSize(width: 0, height: -14), blur: 28, color: CGColor(gray: 0.0, alpha: 0.34))
ctx.addEllipse(in: ballRect)
ctx.setFillColor(CGColor(red: 0.99, green: 0.99, blue: 1.0, alpha: 1.0))
ctx.fillPath()
ctx.restoreGState()

ctx.saveGState()
ctx.addEllipse(in: ballRect)
ctx.clip()

// Vivid Pokéball crimson-to-coral top half.
let topColors = [
    CGColor(red: 0.84, green: 0.14, blue: 0.18, alpha: 1.0),
    CGColor(red: 0.98, green: 0.30, blue: 0.25, alpha: 1.0),
    CGColor(red: 1.00, green: 0.46, blue: 0.32, alpha: 1.0),
] as CFArray
if let topGrad = CGGradient(colorsSpace: colorSpace, colors: topColors, locations: [0.0, 0.65, 1.0]) {
    ctx.saveGState()
    ctx.clip(to: CGRect(x: ballRect.minX, y: center.y, width: ballRect.width, height: radius))
    ctx.drawLinearGradient(
        topGrad,
        start: CGPoint(x: center.x, y: center.y),
        end: CGPoint(x: center.x - 60, y: ballRect.maxY),
        options: []
    )
    ctx.restoreGState()
}

// Crisp glossy white arc highlight on upper-left of Pokéball.
ctx.setFillColor(CGColor(red: 1.0, green: 1.0, blue: 1.0, alpha: 0.28))
ctx.fillEllipse(in: CGRect(x: center.x - 165, y: center.y + 68, width: 175, height: 112))

// Subtle cool shadow on lower half.
let bottomColors = [
    CGColor(red: 0.86, green: 0.91, blue: 0.96, alpha: 1.0),
    CGColor(red: 0.99, green: 0.99, blue: 1.00, alpha: 1.0),
] as CFArray
if let botGrad = CGGradient(colorsSpace: colorSpace, colors: bottomColors, locations: [0.0, 1.0]) {
    ctx.saveGState()
    ctx.clip(to: CGRect(x: ballRect.minX, y: ballRect.minY, width: ballRect.width, height: radius))
    ctx.drawLinearGradient(
        botGrad,
        start: CGPoint(x: center.x, y: ballRect.minY),
        end: CGPoint(x: center.x, y: center.y),
        options: []
    )
    ctx.restoreGState()
}

// Equatorial dark navy band.
ctx.setFillColor(CGColor(red: 0.09, green: 0.13, blue: 0.20, alpha: 1.0))
ctx.fill(CGRect(x: ballRect.minX, y: center.y - 24, width: ballRect.width, height: 48))
ctx.restoreGState()

// Outer ring.
ctx.setStrokeColor(CGColor(red: 0.09, green: 0.13, blue: 0.20, alpha: 1.0))
ctx.setLineWidth(20)
ctx.strokeEllipse(in: ballRect)

// Center button with glowing cyan-emerald core.
ctx.setFillColor(CGColor(red: 0.09, green: 0.13, blue: 0.20, alpha: 1.0))
ctx.fillEllipse(in: CGRect(x: center.x - 80, y: center.y - 80, width: 160, height: 160))

ctx.setFillColor(CGColor(red: 1.0, green: 1.0, blue: 1.0, alpha: 1.0))
ctx.fillEllipse(in: CGRect(x: center.x - 56, y: center.y - 56, width: 112, height: 112))

let coreColors = [
    CGColor(red: 0.12, green: 0.86, blue: 0.68, alpha: 1.0),
    CGColor(red: 0.08, green: 0.58, blue: 0.88, alpha: 1.0),
] as CFArray
ctx.saveGState()
ctx.addEllipse(in: CGRect(x: center.x - 34, y: center.y - 34, width: 68, height: 68))
ctx.clip()
if let coreGrad = CGGradient(colorsSpace: colorSpace, colors: coreColors, locations: [0.0, 1.0]) {
    ctx.drawLinearGradient(
        coreGrad,
        start: CGPoint(x: center.x - 34, y: center.y + 34),
        end: CGPoint(x: center.x + 34, y: center.y - 34),
        options: []
    )
}
ctx.restoreGState()

// Subtle luminous squircle rim.
ctx.setStrokeColor(CGColor(red: 1.0, green: 1.0, blue: 1.0, alpha: 0.26))
ctx.setLineWidth(6)
ctx.addPath(CGPath(roundedRect: tile.insetBy(dx: 3, dy: 3), cornerWidth: 189, cornerHeight: 189, transform: nil))
ctx.strokePath()

ctx.restoreGState()

guard let icon = ctx.makeImage(),
      let destination = CGImageDestinationCreateWithURL(outputURL, UTType.png.identifier as CFString, 1, nil)
else {
    fail("Could not encode the icon PNG.")
}
CGImageDestinationAddImage(destination, icon, nil)
guard CGImageDestinationFinalize(destination) else {
    fail("Could not write the icon file.")
}
