/**
 * The closed material palette (Phase 7 brief D3): the model names a
 * material, never a colour. Colours are linear-ish sRGB components in
 * [0, 1]; nothing is emissive, so after ACES tone mapping with a fixed
 * exposure no surface can be pushed above white (brief D12, "no
 * overbright"). An unknown name falls back to `steel`.
 */

export interface PaletteEntry {
  /** sRGB components, each in [0, 1]. */
  color: [number, number, number];
  metalness: number;
  roughness: number;
  opacity: number;
}

export const PALETTE: Readonly<Record<string, PaletteEntry>> = {
  steel: { color: [0.62, 0.64, 0.67], metalness: 0.85, roughness: 0.35, opacity: 1 },
  aluminium: { color: [0.8, 0.82, 0.84], metalness: 0.8, roughness: 0.3, opacity: 1 },
  brass: { color: [0.78, 0.63, 0.3], metalness: 0.85, roughness: 0.3, opacity: 1 },
  copper: { color: [0.76, 0.45, 0.3], metalness: 0.85, roughness: 0.3, opacity: 1 },
  gold: { color: [0.9, 0.73, 0.32], metalness: 0.9, roughness: 0.25, opacity: 1 },
  wood: { color: [0.55, 0.38, 0.22], metalness: 0, roughness: 0.8, opacity: 1 },
  glass: { color: [0.75, 0.85, 0.9], metalness: 0, roughness: 0.05, opacity: 0.35 },
  rubber: { color: [0.12, 0.12, 0.13], metalness: 0, roughness: 0.95, opacity: 1 },
  plastic_white: { color: [0.9, 0.9, 0.88], metalness: 0, roughness: 0.5, opacity: 1 },
  plastic_black: { color: [0.1, 0.1, 0.11], metalness: 0, roughness: 0.5, opacity: 1 },
  plastic_red: { color: [0.78, 0.16, 0.14], metalness: 0, roughness: 0.5, opacity: 1 },
  plastic_blue: { color: [0.15, 0.35, 0.78], metalness: 0, roughness: 0.5, opacity: 1 },
  plastic_green: { color: [0.18, 0.6, 0.28], metalness: 0, roughness: 0.5, opacity: 1 },
  plastic_yellow: { color: [0.92, 0.78, 0.18], metalness: 0, roughness: 0.5, opacity: 1 },
};

const clamp01 = (value: number) => (Number.isFinite(value) ? Math.min(1, Math.max(0, value)) : 0);

/** The palette entry for `name`, every component clamped to [0, 1]. */
export function paletteEntry(name: string): PaletteEntry {
  const entry = Object.hasOwn(PALETTE, name) ? PALETTE[name]! : PALETTE.steel!;
  return {
    color: [clamp01(entry.color[0]), clamp01(entry.color[1]), clamp01(entry.color[2])],
    metalness: clamp01(entry.metalness),
    roughness: clamp01(entry.roughness),
    opacity: clamp01(entry.opacity),
  };
}

/** CSS swatch for the part list (a fixed rgb() string built from numbers only). */
export function swatch(name: string): string {
  const [r, g, b] = paletteEntry(name).color.map((c) => Math.round(c * 255));
  return `rgb(${r}, ${g}, ${b})`;
}
