import AppKit
import SwiftUI

enum AppAppearanceMode: String, CaseIterable, Identifiable {
    case system
    case light
    case dark

    var id: String { rawValue }

    var title: String {
        switch self {
        case .system: "Match System"
        case .light: "Light"
        case .dark: "Dark"
        }
    }

    var colorScheme: ColorScheme? {
        switch self {
        case .system: nil
        case .light: .light
        case .dark: .dark
        }
    }
}

/// Adaptive Light/Dark color palettes that tint both the left sidebar rail and right content pane
/// with distinct, harmonious shades of the chosen color.
enum AppBackgroundPalette: String, CaseIterable, Identifiable {
    case emerald
    case ocean
    case cobalt
    case crimson
    case amethyst
    case amber
    case forest
    case slate

    var id: String { rawValue }

    var title: String {
        switch self {
        case .emerald: "Emerald"
        case .ocean: "Ocean"
        case .cobalt: "Cobalt"
        case .crimson: "Crimson"
        case .amethyst: "Amethyst"
        case .amber: "Amber"
        case .forest: "Forest"
        case .slate: "Slate"
        }
    }

    var subtitle: String {
        switch self {
        case .emerald: "Mint & pine"
        case .ocean: "Coastal teal"
        case .cobalt: "Sapphire blue"
        case .crimson: "Ruby & coral"
        case .amethyst: "Royal violet"
        case .amber: "Gold & bronze"
        case .forest: "Sage & moss"
        case .slate: "Cool graphite"
        }
    }

    private typealias RGB = (r: CGFloat, g: CGFloat, b: CGFloat)

    private static func dynamic(light: RGB, dark: RGB, lightAlpha: CGFloat = 1, darkAlpha: CGFloat = 1) -> Color {
        Color(nsColor: NSColor(name: nil) { appearance in
            let isDark = appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
            let c = isDark ? dark : light
            let a = isDark ? darkAlpha : lightAlpha
            return NSColor(srgbRed: c.r, green: c.g, blue: c.b, alpha: a)
        })
    }

    var accent: Color {
        switch self {
        case .emerald: Color(red: 0.09, green: 0.68, blue: 0.56)
        case .ocean: Color(red: 0.06, green: 0.62, blue: 0.78)
        case .cobalt: Color(red: 0.22, green: 0.50, blue: 0.96)
        case .crimson: Color(red: 0.90, green: 0.26, blue: 0.28)
        case .amethyst: Color(red: 0.55, green: 0.34, blue: 0.94)
        case .amber: Color(red: 0.92, green: 0.58, blue: 0.10)
        case .forest: Color(red: 0.16, green: 0.68, blue: 0.36)
        case .slate: Color(red: 0.42, green: 0.49, blue: 0.59)
        }
    }

    /// Deeper/richer shade for the left sidebar rail.
    var sidebarBackground: Color {
        switch self {
        case .emerald: Self.dynamic(light: (0.80, 0.94, 0.89), dark: (0.06, 0.16, 0.15))
        case .ocean: Self.dynamic(light: (0.79, 0.92, 0.96), dark: (0.06, 0.14, 0.20))
        case .cobalt: Self.dynamic(light: (0.82, 0.88, 0.98), dark: (0.07, 0.12, 0.24))
        case .crimson: Self.dynamic(light: (0.98, 0.83, 0.85), dark: (0.20, 0.08, 0.12))
        case .amethyst: Self.dynamic(light: (0.89, 0.84, 0.98), dark: (0.14, 0.09, 0.23))
        case .amber: Self.dynamic(light: (0.98, 0.89, 0.75), dark: (0.19, 0.13, 0.07))
        case .forest: Self.dynamic(light: (0.82, 0.93, 0.83), dark: (0.08, 0.16, 0.10))
        case .slate: Self.dynamic(light: (0.87, 0.89, 0.93), dark: (0.09, 0.11, 0.14))
        }
    }

    /// Complementary lighter/brighter shade for the right content pane.
    var detailBackground: Color {
        switch self {
        case .emerald: Self.dynamic(light: (0.90, 0.97, 0.95), dark: (0.09, 0.22, 0.19))
        case .ocean: Self.dynamic(light: (0.89, 0.96, 0.99), dark: (0.08, 0.19, 0.27))
        case .cobalt: Self.dynamic(light: (0.91, 0.94, 0.99), dark: (0.10, 0.16, 0.31))
        case .crimson: Self.dynamic(light: (0.99, 0.92, 0.93), dark: (0.26, 0.11, 0.15))
        case .amethyst: Self.dynamic(light: (0.94, 0.91, 0.99), dark: (0.19, 0.12, 0.30))
        case .amber: Self.dynamic(light: (0.99, 0.95, 0.88), dark: (0.25, 0.17, 0.09))
        case .forest: Self.dynamic(light: (0.91, 0.97, 0.91), dark: (0.11, 0.21, 0.13))
        case .slate: Self.dynamic(light: (0.94, 0.95, 0.97), dark: (0.12, 0.14, 0.19))
        }
    }

    private var detailSecondary: Color {
        switch self {
        case .emerald: Self.dynamic(light: (0.95, 0.99, 0.98), dark: (0.07, 0.17, 0.17))
        case .ocean: Self.dynamic(light: (0.94, 0.98, 1.00), dark: (0.06, 0.15, 0.22))
        case .cobalt: Self.dynamic(light: (0.95, 0.97, 1.00), dark: (0.08, 0.13, 0.25))
        case .crimson: Self.dynamic(light: (1.00, 0.96, 0.96), dark: (0.20, 0.09, 0.13))
        case .amethyst: Self.dynamic(light: (0.97, 0.95, 1.00), dark: (0.15, 0.10, 0.24))
        case .amber: Self.dynamic(light: (1.00, 0.97, 0.93), dark: (0.20, 0.14, 0.08))
        case .forest: Self.dynamic(light: (0.95, 0.98, 0.95), dark: (0.08, 0.17, 0.11))
        case .slate: Self.dynamic(light: (0.97, 0.98, 0.99), dark: (0.10, 0.12, 0.16))
        }
    }

    var detailGradient: LinearGradient {
        LinearGradient(
            colors: [detailBackground, detailSecondary],
            startPoint: .topLeading,
            endPoint: .bottomTrailing
        )
    }

    /// Elevated card fill harmonized with the active background color in both Light and Dark mode.
    var cardSurface: Color {
        switch self {
        case .emerald: Self.dynamic(light: (1, 1, 1), dark: (0.12, 0.27, 0.24), lightAlpha: 0.78, darkAlpha: 0.88)
        case .ocean: Self.dynamic(light: (1, 1, 1), dark: (0.11, 0.24, 0.33), lightAlpha: 0.78, darkAlpha: 0.88)
        case .cobalt: Self.dynamic(light: (1, 1, 1), dark: (0.13, 0.21, 0.38), lightAlpha: 0.78, darkAlpha: 0.88)
        case .crimson: Self.dynamic(light: (1, 1, 1), dark: (0.32, 0.14, 0.20), lightAlpha: 0.78, darkAlpha: 0.88)
        case .amethyst: Self.dynamic(light: (1, 1, 1), dark: (0.24, 0.16, 0.37), lightAlpha: 0.78, darkAlpha: 0.88)
        case .amber: Self.dynamic(light: (1, 1, 1), dark: (0.31, 0.22, 0.12), lightAlpha: 0.80, darkAlpha: 0.88)
        case .forest: Self.dynamic(light: (1, 1, 1), dark: (0.14, 0.26, 0.17), lightAlpha: 0.78, darkAlpha: 0.88)
        case .slate: Self.dynamic(light: (1, 1, 1), dark: (0.16, 0.19, 0.25), lightAlpha: 0.82, darkAlpha: 0.90)
        }
    }

    var cardBorder: Color {
        accent.opacity(0.28)
    }
}

private struct PoGOPaletteKey: EnvironmentKey {
    static let defaultValue: AppBackgroundPalette = .emerald
}

extension EnvironmentValues {
    var pogoPalette: AppBackgroundPalette {
        get { self[PoGOPaletteKey.self] }
        set { self[PoGOPaletteKey.self] = newValue }
    }
}

/// Visual 8-color background palette selector with dual-pane (left rail + right content) previews.
struct BackgroundThemePickerView: View {
    @Binding var selectedPalette: AppBackgroundPalette
    @Binding var appearanceMode: AppAppearanceMode

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            VStack(alignment: .leading, spacing: 6) {
                Text("Background Color")
                    .font(.system(size: 16, weight: .bold, design: .rounded))
                Text("Tints both the left sidebar rail and the right content area with complementary shades. Adapts automatically to Light and Dark mode.")
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }

            LazyVGrid(columns: [GridItem(.adaptive(minimum: 175), spacing: 12)], spacing: 12) {
                ForEach(AppBackgroundPalette.allCases) { option in
                    let isSelected = option == selectedPalette
                    Button {
                        withAnimation(.easeInOut(duration: 0.18)) {
                            selectedPalette = option
                        }
                    } label: {
                        VStack(alignment: .leading, spacing: 8) {
                            // Mini two-pane preview: left rail shade + right content shade
                            HStack(spacing: 0) {
                                option.sidebarBackground
                                    .frame(width: 46)
                                    .overlay(alignment: .topLeading) {
                                        VStack(alignment: .leading, spacing: 4) {
                                            RoundedRectangle(cornerRadius: 2)
                                                .fill(option.accent)
                                                .frame(width: 24, height: 5)
                                            RoundedRectangle(cornerRadius: 2)
                                                .fill(.secondary.opacity(0.35))
                                                .frame(width: 18, height: 4)
                                            RoundedRectangle(cornerRadius: 2)
                                                .fill(.secondary.opacity(0.25))
                                                .frame(width: 22, height: 4)
                                        }
                                        .padding(7)
                                    }
                                Rectangle()
                                    .fill(option.accent.opacity(0.22))
                                    .frame(width: 1)
                                option.detailBackground
                                    .overlay(alignment: .topLeading) {
                                        VStack(alignment: .leading, spacing: 5) {
                                            RoundedRectangle(cornerRadius: 4)
                                                .fill(option.cardSurface)
                                                .overlay(RoundedRectangle(cornerRadius: 4).strokeBorder(option.cardBorder, lineWidth: 0.6))
                                                .frame(height: 18)
                                            HStack(spacing: 5) {
                                                RoundedRectangle(cornerRadius: 3)
                                                    .fill(option.accent.opacity(0.75))
                                                    .frame(width: 28, height: 10)
                                                RoundedRectangle(cornerRadius: 3)
                                                    .fill(option.cardSurface)
                                                    .frame(height: 10)
                                            }
                                        }
                                        .padding(8)
                                    }
                            }
                            .frame(height: 54)
                            .clipShape(RoundedRectangle(cornerRadius: 9, style: .continuous))
                            .overlay(
                                RoundedRectangle(cornerRadius: 9, style: .continuous)
                                    .strokeBorder(option.accent.opacity(0.35), lineWidth: 1)
                            )

                            HStack(spacing: 6) {
                                Circle()
                                    .fill(option.accent)
                                    .frame(width: 10, height: 10)
                                VStack(alignment: .leading, spacing: 1) {
                                    Text(option.title)
                                        .font(.system(size: 13, weight: .bold, design: .rounded))
                                        .foregroundStyle(.primary)
                                    Text(option.subtitle)
                                        .font(.caption2)
                                        .foregroundStyle(.secondary)
                                }
                                Spacer()
                                if isSelected {
                                    Image(systemName: "checkmark.circle.fill")
                                        .foregroundStyle(option.accent)
                                        .font(.system(size: 16))
                                }
                            }
                        }
                        .padding(10)
                        .background(
                            isSelected ? option.accent.opacity(0.14) : selectedPalette.cardSurface,
                            in: RoundedRectangle(cornerRadius: 13, style: .continuous)
                        )
                        .overlay(
                            RoundedRectangle(cornerRadius: 13, style: .continuous)
                                .strokeBorder(isSelected ? option.accent : selectedPalette.cardBorder, lineWidth: isSelected ? 2 : 1)
                        )
                    }
                    .buttonStyle(.plain)
                }
            }

            Divider()

            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Appearance Mode")
                        .font(.system(size: 14, weight: .bold, design: .rounded))
                    Text("Follow macOS Light/Dark mode or lock this app to Light or Dark.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Spacer()
                Picker("Appearance", selection: $appearanceMode) {
                    ForEach(AppAppearanceMode.allCases) { mode in
                        Text(mode.title).tag(mode)
                    }
                }
                .labelsHidden()
                .pickerStyle(.segmented)
                .frame(width: 270)
            }
        }
    }
}

/// Pokémon GO inspired design system: vibrant map teal-emerald gradients,
/// Pokéball crimson accents, Lucky gold highlights, and rounded game-companion typography.
enum PoGOTheme {
    // Core signature hues
    static let ballRed = Color(red: 0.93, green: 0.24, blue: 0.23)
    static let ballCoral = Color(red: 0.99, green: 0.42, blue: 0.32)
    static let mapMint = Color(red: 0.14, green: 0.80, blue: 0.65)
    static let mapTeal = Color(red: 0.06, green: 0.60, blue: 0.58)
    static let pokeStopBlue = Color(red: 0.13, green: 0.56, blue: 0.92)
    static let stardustIndigo = Color(red: 0.36, green: 0.34, blue: 0.88)
    static let luckyGold = Color(red: 0.95, green: 0.67, blue: 0.10)
    static let sunriseOrange = Color(red: 0.97, green: 0.48, blue: 0.15)
    static let giftPink = Color(red: 0.90, green: 0.25, blue: 0.55)
    static let raidPurple = Color(red: 0.56, green: 0.28, blue: 0.86)
    static let consoleBg = Color(red: 0.07, green: 0.10, blue: 0.16)
    static let consoleText = Color(red: 0.89, green: 0.96, blue: 0.95)
    static let consoleBgNS = NSColor(srgbRed: 0.07, green: 0.10, blue: 0.16, alpha: 1.0)
    static let consoleTextNS = NSColor(srgbRed: 0.89, green: 0.96, blue: 0.95, alpha: 1.0)

    // Iconic Pokémon GO gradients
    static let actionGradient = LinearGradient(
        colors: [mapMint, mapTeal],
        startPoint: .topLeading,
        endPoint: .bottomTrailing
    )

    static let heroGradient = LinearGradient(
        colors: [
            Color(red: 0.07, green: 0.20, blue: 0.38),
            Color(red: 0.08, green: 0.44, blue: 0.54),
            Color(red: 0.11, green: 0.66, blue: 0.56),
        ],
        startPoint: .topLeading,
        endPoint: .bottomTrailing
    )

    static let dailyGradient = LinearGradient(
        colors: [Color(red: 0.93, green: 0.44, blue: 0.16), Color(red: 0.96, green: 0.69, blue: 0.16)],
        startPoint: .topLeading,
        endPoint: .bottomTrailing
    )

    static let socialGradient = LinearGradient(
        colors: [Color(red: 0.86, green: 0.22, blue: 0.48), Color(red: 0.42, green: 0.33, blue: 0.88)],
        startPoint: .topLeading,
        endPoint: .bottomTrailing
    )

    static let tradingGradient = LinearGradient(
        colors: [Color(red: 0.08, green: 0.55, blue: 0.84), Color(red: 0.12, green: 0.74, blue: 0.63)],
        startPoint: .topLeading,
        endPoint: .bottomTrailing
    )

    static let storageGradient = LinearGradient(
        colors: [Color(red: 0.76, green: 0.18, blue: 0.30), Color(red: 0.48, green: 0.22, blue: 0.78)],
        startPoint: .topLeading,
        endPoint: .bottomTrailing
    )

    static let fleetGradient = LinearGradient(
        colors: [Color(red: 0.12, green: 0.32, blue: 0.72), Color(red: 0.06, green: 0.62, blue: 0.74)],
        startPoint: .topLeading,
        endPoint: .bottomTrailing
    )

    static let destructiveGradient = LinearGradient(
        colors: [Color(red: 0.90, green: 0.22, blue: 0.24), Color(red: 0.74, green: 0.12, blue: 0.18)],
        startPoint: .topLeading,
        endPoint: .bottomTrailing
    )

    static let canvasTint = LinearGradient(
        colors: [
            Color(nsColor: .windowBackgroundColor),
            mapMint.opacity(0.05),
            pokeStopBlue.opacity(0.04),
        ],
        startPoint: .topLeading,
        endPoint: .bottomTrailing
    )
}

/// Crisp vector Pokéball emblem for headers, watermarks, and sidebar branding.
struct PoGOBallMark: View {
    var size: CGFloat = 28
    var topColor: Color = PoGOTheme.ballRed
    var centerColor: Color = PoGOTheme.mapMint
    var monochrome: Bool = false

    var body: some View {
        Canvas { ctx, sz in
            let s = min(sz.width, sz.height)
            let inset = s * 0.06
            let rect = CGRect(x: inset, y: inset, width: s - inset * 2, height: s - inset * 2)
            let midY = rect.midY
            let stroke = max(1.5, s * 0.075)

            // Base circle
            let circle = Path(ellipseIn: rect)
            if monochrome {
                ctx.stroke(circle, with: .color(.white.opacity(0.35)), lineWidth: stroke)
            } else {
                // Bottom half (clean white)
                ctx.fill(circle, with: .color(.white))
                // Top half (Pokéball red)
                ctx.drawLayer { layer in
                    layer.clip(to: circle)
                    layer.fill(
                        Path(CGRect(x: rect.minX, y: rect.minY, width: rect.width, height: rect.height / 2)),
                        with: .linearGradient(
                            Gradient(colors: [PoGOTheme.ballCoral, topColor]),
                            startPoint: CGPoint(x: rect.midX, y: rect.minY),
                            endPoint: CGPoint(x: rect.midX, y: midY)
                        )
                    )
                    // Center band
                    layer.fill(
                        Path(CGRect(x: rect.minX, y: midY - stroke * 0.65, width: rect.width, height: stroke * 1.3)),
                        with: .color(Color(red: 0.10, green: 0.14, blue: 0.20))
                    )
                }
                ctx.stroke(circle, with: .color(Color(red: 0.10, green: 0.14, blue: 0.20)), lineWidth: stroke)
            }

            // Center button
            let outerR = rect.width * 0.18
            let innerR = rect.width * 0.105
            let outerBtn = Path(ellipseIn: CGRect(x: rect.midX - outerR, y: midY - outerR, width: outerR * 2, height: outerR * 2))
            let innerBtn = Path(ellipseIn: CGRect(x: rect.midX - innerR, y: midY - innerR, width: innerR * 2, height: innerR * 2))
            if monochrome {
                var band = Path()
                band.move(to: CGPoint(x: rect.minX, y: midY))
                band.addLine(to: CGPoint(x: rect.midX - outerR, y: midY))
                band.move(to: CGPoint(x: rect.midX + outerR, y: midY))
                band.addLine(to: CGPoint(x: rect.maxX, y: midY))
                ctx.stroke(band, with: .color(.white.opacity(0.35)), lineWidth: stroke)
                ctx.stroke(outerBtn, with: .color(.white.opacity(0.4)), lineWidth: stroke)
                ctx.fill(innerBtn, with: .color(.white.opacity(0.25)))
            } else {
                ctx.fill(outerBtn, with: .color(Color(red: 0.10, green: 0.14, blue: 0.20)))
                let whiteRingR = rect.width * 0.135
                let whiteRing = Path(ellipseIn: CGRect(x: rect.midX - whiteRingR, y: midY - whiteRingR, width: whiteRingR * 2, height: whiteRingR * 2))
                ctx.fill(whiteRing, with: .color(.white))
                ctx.fill(innerBtn, with: .color(centerColor))
            }
        }
        .frame(width: size, height: size)
    }
}

/// Iconic Pokémon GO pill-shaped gradient primary button.
struct PoGOPrimaryButtonStyle: ButtonStyle {
    var gradient: LinearGradient = PoGOTheme.actionGradient
    @Environment(\.isEnabled) private var isEnabled

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: 13, weight: .bold, design: .rounded))
            .foregroundStyle(.white)
            .padding(.horizontal, 16)
            .padding(.vertical, 7)
            .background(
                Capsule()
                    .fill(gradient)
                    .opacity(isEnabled ? (configuration.isPressed ? 0.82 : 1.0) : 0.38)
            )
            .overlay(
                Capsule()
                    .strokeBorder(.white.opacity(isEnabled ? 0.28 : 0.08), lineWidth: 1)
            )
            .shadow(color: isEnabled ? PoGOTheme.mapTeal.opacity(0.28) : .clear, radius: 5, y: 2)
            .scaleEffect(configuration.isPressed ? 0.97 : 1.0)
            .animation(.easeOut(duration: 0.12), value: configuration.isPressed)
    }
}

/// Clean tinted pill button for Plan, Dry Run, Check, and secondary actions.
struct PoGOSecondaryButtonStyle: ButtonStyle {
    var accent: Color = PoGOTheme.pokeStopBlue
    @Environment(\.isEnabled) private var isEnabled

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: 12.5, weight: .semibold, design: .rounded))
            .foregroundStyle(isEnabled ? accent : Color.secondary)
            .padding(.horizontal, 13)
            .padding(.vertical, 6.5)
            .background(
                Capsule()
                    .fill(accent.opacity(isEnabled ? (configuration.isPressed ? 0.22 : 0.12) : 0.05))
            )
            .overlay(
                Capsule()
                    .strokeBorder(accent.opacity(isEnabled ? 0.34 : 0.12), lineWidth: 1)
            )
            .scaleEffect(configuration.isPressed ? 0.97 : 1.0)
            .animation(.easeOut(duration: 0.12), value: configuration.isPressed)
    }
}

/// Destructive Pokéball-crimson pill button for Stop, Transfer, and Remove actions.
struct PoGODestructiveButtonStyle: ButtonStyle {
    @Environment(\.isEnabled) private var isEnabled

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: 12.5, weight: .bold, design: .rounded))
            .foregroundStyle(.white)
            .padding(.horizontal, 14)
            .padding(.vertical, 6.5)
            .background(
                Capsule()
                    .fill(PoGOTheme.destructiveGradient)
                    .opacity(isEnabled ? (configuration.isPressed ? 0.80 : 1.0) : 0.35)
            )
            .overlay(
                Capsule()
                    .strokeBorder(.white.opacity(0.22), lineWidth: 1)
            )
            .scaleEffect(configuration.isPressed ? 0.97 : 1.0)
            .animation(.easeOut(duration: 0.12), value: configuration.isPressed)
    }
}

/// Vibrant rounded gradient hero header with translucent Pokéball motif.
struct PoGOHeroHeader<Trailing: View>: View {
    let title: String
    let subtitle: String
    let icon: String
    let gradient: LinearGradient
    @ViewBuilder let trailing: Trailing

    init(
        title: String,
        subtitle: String,
        icon: String,
        gradient: LinearGradient,
        @ViewBuilder trailing: () -> Trailing = { EmptyView() }
    ) {
        self.title = title
        self.subtitle = subtitle
        self.icon = icon
        self.gradient = gradient
        self.trailing = trailing()
    }

    var body: some View {
        HStack(alignment: .center, spacing: 16) {
            ZStack {
                RoundedRectangle(cornerRadius: 14, style: .continuous)
                    .fill(.white.opacity(0.18))
                    .frame(width: 52, height: 52)
                Image(systemName: icon)
                    .font(.system(size: 24, weight: .bold))
                    .foregroundStyle(.white)
            }

            VStack(alignment: .leading, spacing: 4) {
                Text(title)
                    .font(.system(size: 26, weight: .heavy, design: .rounded))
                    .foregroundStyle(.white)
                    .lineLimit(1)
                    .minimumScaleFactor(0.8)
                Text(subtitle)
                    .font(.system(size: 13.5, weight: .medium, design: .rounded))
                    .foregroundStyle(.white.opacity(0.88))
                    .lineLimit(3)
            }
            .layoutPriority(1)

            Spacer(minLength: 12)
            trailing
        }
        .padding(.horizontal, 22)
        .padding(.vertical, 18)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background {
            ZStack(alignment: .trailing) {
                gradient

                // Decorative translucent Pokéball & radar rings
                ZStack {
                    Circle()
                        .strokeBorder(.white.opacity(0.08), lineWidth: 2)
                        .frame(width: 190, height: 190)
                    PoGOBallMark(size: 124, monochrome: true)
                        .opacity(0.55)
                        .rotationEffect(.degrees(-16))
                }
                .offset(x: 24, y: 10)
            }
        }
        .clipShape(RoundedRectangle(cornerRadius: 18, style: .continuous))
        .shadow(color: .black.opacity(0.14), radius: 10, y: 4)
    }
}

/// Colored square icon medallion used in sidebar rows and workflow cards.
struct PoGOIconMedallion: View {
    let icon: String
    let color: Color
    var size: CGFloat = 28

    var body: some View {
        ZStack {
            RoundedRectangle(cornerRadius: size * 0.28, style: .continuous)
                .fill(
                    LinearGradient(
                        colors: [color.opacity(0.95), color.opacity(0.72)],
                        startPoint: .topLeading,
                        endPoint: .bottomTrailing
                    )
                )
            Image(systemName: icon)
                .font(.system(size: size * 0.48, weight: .bold))
                .foregroundStyle(.white)
        }
        .frame(width: size, height: size)
    }
}

/// Crisp game-style tag capsule.
struct PoGOPillBadge: View {
    let text: String
    let color: Color
    var icon: String? = nil

    var body: some View {
        HStack(spacing: 4) {
            if let icon {
                Image(systemName: icon)
                    .font(.system(size: 9.5, weight: .bold))
            }
            Text(text)
                .font(.system(size: 11, weight: .bold, design: .rounded))
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 3)
        .background(color.opacity(0.16), in: Capsule())
        .overlay(Capsule().strokeBorder(color.opacity(0.32), lineWidth: 0.75))
        .foregroundStyle(color)
    }
}
