# ADR-0020: BMP brand on the fabrication-drawing structure

Status: Accepted · 2026-12-08 · amends ADR-0019 (colours, typography, radii); the structure of ADR-0019 stays

## Context
The product is shown to Polish manufacturing companies under the owner's personal brand BMP (design system "BMP" v2, 2026-12-03: Mgła / Oberżyna / Lawenda / Miedź, Instrument Sans, one 6 px radius, a Lawenda→Miedź gradient used sparingly, sentence case, no blue or green accents). The ADR-0019 palette (vellum green-grey, solder-mask green, gold, violet/green provenance) and its type (Archivo 125/800, Martian Mono) do not match that brand. A preview that dropped the drawing structure (zone frame, title block, board panel, vias, hatching) was rejected by the owner: the drawing structure is what gives the product its engineering character.

## Decision
Keep every structural element of ADR-0019 and repaint it in BMP:

- **Kept as in ADR-0019:** `Sheet` with the A–H / 1–6 zone frame, `TitleBlock` in the bottom-right corner, `MaskPanel` with four mounting holes, `ViaTimeline` with vias and tracks, 135° hatching of the empty cell, provenance coded by glyph shape.
- **Colours** (tokens keep their ADR-0019 names): `vellum` = Mgła `#f3f1f5`, `sheet` = white, `ink` = Oberżyna `#2a1b2d`, `muted` = `#65586b`, `line` = `#dcd5e0`, `mask` = Oberżyna, `silk` = white, `gold` = Miedź `#d9784a` (mounting holes, small signals only), new `lavender` `#b3a3f2`, `copper` `#d9784a`, `muted-dark` `#cfc6d6`. Provenance: agent LLM / variant A = deep lavender `#5f4bd0`, rule / variant B = deep copper `#9a4b26` (both ≥ 4.5:1 on white), status ok keeps a muted green (state, not a brand accent), error = `#b3261e`.
- **Typography:** Instrument Sans 400/600/700 (self-hosted woff2, latin + latin-ext) is the only family; technical data uses it with tabular figures instead of Martian Mono. Screen titles 40 px / 400, section headings 24 px / 600, body 16 px, column headers 13 px / 600 in `muted`. No all-caps text, the silkscreen line included.
- **Radius:** 6 px for controls, chips and the board panel; the sheet stays square.
- **Gradient** (Lawenda → Miedź, 90°) only in three places: the BMP logo, the active navigation item (3 px left edge) and one highlighted figure or series (LLM cost on Start, variant B bars on the A/B panel).
- **Focus:** 2 px Lawenda ring with 2 px offset.
- **Logo:** the BMP monogram with its dimension line (SVG, `BmpLogo`) at the top of the navigation, on the sign-in screen and in the phone header; "BOM Agent" stays as the product name next to it.
- **Start** gains the BMP "Liczby" row (projects, runs, LLM cost this month) above the device templates.

## Consequences
- `apps/web/src/styles.css` holds the BMP tokens and `@font-face` rules; `@fontsource-variable/archivo` and `@fontsource/martian-mono` are no longer imported (dependencies can be dropped later).
- `docs/design/UX_GUIDELINES.md` §2–§3 still describe the ADR-0019 palette and type; where they disagree, this ADR wins.
- Visual baselines (`e2e/visual.spec.ts` screenshots) change; behaviour, accessible names and i18n keys do not, except three new `start.kpi*` keys (PL + EN).
- The Lawenda focus ring is below 3:1 on Mgła; this follows the brand book and is a known trade-off to revisit if an accessibility audit flags it.

## Alternatives considered
- Recolour only (keep Archivo and Martian Mono) – rejected: the brand has one family.
- Drop the drawing structure for plain BMP cards – rejected by the owner after a preview: loses the engineering character.
