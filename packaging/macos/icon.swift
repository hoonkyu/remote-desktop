// Builds the Mac app icon and the web PNG from client/web/icon.svg alone.
//   icon.swift <icon.svg> <out.iconset>     10 images for the Mac app (bundled with iconutil)
//   icon.swift <icon.svg> <out.png>         180×180. Filled as a square because the device rounds the corners
import AppKit

let args = CommandLine.arguments
func image(_ svg: String) -> NSImage { NSImage(data: Data(svg.utf8))! }
func draw(_ picture: NSImage, _ pixels: Int, margin: CGFloat, to path: String) {
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: pixels, pixelsHigh: pixels, bitsPerSample: 8, samplesPerPixel: 4,
                               hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
    let size = CGFloat(pixels)
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    NSGraphicsContext.current!.imageInterpolation = .high
    picture.draw(in: NSRect(x: 0, y: 0, width: size, height: size).insetBy(dx: size * margin, dy: size * margin))
    NSGraphicsContext.current!.flushGraphics()
    try! rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: path))
}
let svg = try! String(contentsOfFile: args[1], encoding: .utf8)
if args[2].hasSuffix(".png") {
    draw(image(svg.replacingOccurrences(of: "rx=\"114\"", with: "rx=\"0\"")), 180, margin: 0, to: args[2])
} else {
    try! FileManager.default.createDirectory(atPath: args[2], withIntermediateDirectories: true)
    for size in [16, 32, 128, 256, 512] {
        for scale in [1, 2] {
            // Apple's icon grid uses the central 824 of 1024.
            draw(image(svg), size * scale, margin: 100.0 / 1024, to: "\(args[2])/icon_\(size)x\(size)\(scale == 2 ? "@2x" : "").png")
        }
    }
}
