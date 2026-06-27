---
name: Premium Editorial News
colors:
  surface: '#faf9f8'
  surface-dim: '#dadad9'
  surface-bright: '#faf9f8'
  surface-container-lowest: '#ffffff'
  surface-container-low: '#f4f3f2'
  surface-container: '#eeeeed'
  surface-container-high: '#e9e8e7'
  surface-container-highest: '#e3e2e1'
  on-surface: '#1a1c1c'
  on-surface-variant: '#44474a'
  inverse-surface: '#2f3130'
  inverse-on-surface: '#f1f0f0'
  outline: '#75777a'
  outline-variant: '#c5c6ca'
  surface-tint: '#5d5e61'
  primary: '#000101'
  on-primary: '#ffffff'
  primary-container: '#1a1c1e'
  on-primary-container: '#838486'
  inverse-primary: '#c6c6c9'
  secondary: '#b22b1d'
  on-secondary: '#ffffff'
  secondary-container: '#fe624e'
  on-secondary-container: '#650000'
  tertiary: '#000001'
  on-tertiary: '#ffffff'
  tertiary-container: '#001a42'
  on-tertiary-container: '#6383c5'
  error: '#ba1a1a'
  on-error: '#ffffff'
  error-container: '#ffdad6'
  on-error-container: '#93000a'
  primary-fixed: '#e2e2e5'
  primary-fixed-dim: '#c6c6c9'
  on-primary-fixed: '#1a1c1e'
  on-primary-fixed-variant: '#454749'
  secondary-fixed: '#ffdad4'
  secondary-fixed-dim: '#ffb4a8'
  on-secondary-fixed: '#410000'
  on-secondary-fixed-variant: '#8f0f07'
  tertiary-fixed: '#d8e2ff'
  tertiary-fixed-dim: '#aec6ff'
  on-tertiary-fixed: '#001a42'
  on-tertiary-fixed-variant: '#224583'
  background: '#faf9f8'
  on-background: '#1a1c1c'
  surface-variant: '#e3e2e1'
  surface-muted: '#F5F1ED'
  border-subtle: '#E2E2E2'
  text-secondary: '#4A4D50'
typography:
  headline-xl:
    fontFamily: Playfair Display
    fontSize: 48px
    fontWeight: '700'
    lineHeight: 56px
    letterSpacing: -0.02em
  headline-lg:
    fontFamily: Playfair Display
    fontSize: 32px
    fontWeight: '700'
    lineHeight: 40px
  headline-lg-mobile:
    fontFamily: Playfair Display
    fontSize: 28px
    fontWeight: '700'
    lineHeight: 34px
  headline-md:
    fontFamily: Playfair Display
    fontSize: 24px
    fontWeight: '600'
    lineHeight: 32px
  body-lg:
    fontFamily: Plus Jakarta Sans
    fontSize: 18px
    fontWeight: '400'
    lineHeight: 30px
  body-md:
    fontFamily: Plus Jakarta Sans
    fontSize: 16px
    fontWeight: '400'
    lineHeight: 26px
  label-caps:
    fontFamily: Plus Jakarta Sans
    fontSize: 12px
    fontWeight: '700'
    lineHeight: 16px
    letterSpacing: 0.08em
  caption:
    fontFamily: Plus Jakarta Sans
    fontSize: 14px
    fontWeight: '500'
    lineHeight: 20px
rounded:
  sm: 0.125rem
  DEFAULT: 0.25rem
  md: 0.375rem
  lg: 0.5rem
  xl: 0.75rem
  full: 9999px
spacing:
  base: 8px
  xs: 4px
  sm: 12px
  md: 24px
  lg: 40px
  xl: 64px
  gutter: 24px
  margin-mobile: 16px
  margin-desktop: auto
  container-max: 1280px
---

## Brand & Style

This design system is anchored in the concept of "Digital Heritage"—marrying the authoritative weight of traditional Indian broadsheets with the precision of modern news technology. It targets a discerning audience that values depth, long-form journalism, and a clutter-free reading experience. 

The aesthetic is **Minimalist and Editorial**, characterized by intentional whitespace, a sophisticated use of vertical rhythm, and a restrained color palette that allows photography and headlines to lead. The interface avoids ephemeral trends like neon gradients or heavy shadows, opting instead for a structural, grid-based layout that conveys stability, maturity, and uncompromising trust.

## Colors

The palette is rooted in a warm, paper-like foundation to reduce eye strain during extended reading sessions. 

- **Primary Text:** Deep charcoal (#1A1C1E) is used for maximum legibility and a modern feel, replacing pure black to soften the contrast against the warm background.
- **Accents:** Deep Maroon (#800000) serves as the primary action color for links, active navigation states, and "Breaking News" indicators. Deep Navy (#002F6C) is used sparingly for institutional elements like section headers or category tags to provide a balanced, patriotic, yet global professional tone.
- **Backgrounds:** The primary surface is a warm off-white (#FDFCFB), while a secondary muted tint (#F5F1ED) is used to differentiate sidebar modules or opinion pieces from the main news feed.

## Typography

Typography is the primary driver of hierarchy in this design system. 

- **Headlines:** Uses *Playfair Display*. High-contrast serifs provide the "editorial" voice. Large headlines should use negative letter-spacing for a tighter, more professional appearance.
- **Body:** Uses *Plus Jakarta Sans*. It provides a clean, open counter-form that ensures high legibility on mobile screens without the sterile feel of older system fonts.
- **Labels:** Small, uppercase labels with increased tracking (letter-spacing) are used for category markers (e.g., "POLITICS", "ECONOMY") to differentiate metadata from content.

## Layout & Spacing

The system follows a strict 8px linear scale. The layout is based on a **12-column fixed grid** for desktop (max-width 1280px) and a **4-column fluid grid** for mobile.

- **Vertical Rhythm:** Paragraph spacing and section margins must always be multiples of 8px to maintain a rhythmic, structured feel.
- **Gutters:** Standard 24px gutters provide enough breathing room between content columns, preventing the page from feeling dense or overwhelming.
- **Breakpoints:** 
  - Mobile: < 600px (16px side margins)
  - Tablet: 601px - 1024px (24px side margins)
  - Desktop: > 1025px (Centered container)

## Elevation & Depth

This system avoids the use of shadows to convey depth, relying instead on **structural layering and borders**.

- **Borders:** Use 1px solid lines (#E2E2E2) to separate content blocks, sidebar widgets, and navigation items. This creates a "sheet" effect reminiscent of a physical newspaper.
- **Tonal Layers:** Elevation is represented by subtle background color shifts. Elements that need to stand out (like a "Must Read" card) should use the *surface-muted* background rather than a shadow.
- **Active States:** Subtle 1px borders in *Deep Maroon* or *Deep Navy* are used to indicate focus or active selection.

## Shapes

The shape language is conservative and geometric. 

- **Core Elements:** Buttons and input fields use a soft 4px radius (Level 1).
- **Cards & Containers:** Article cards and featured images use an 8px radius to provide a hint of modern softness while maintaining a formal, structured appearance.
- **Interactive Elements:** Explicitly avoid pill-shaped buttons; use rectangular shapes with minimal rounding to preserve the editorial integrity.

## Components

- **Navigation:** A multi-tier navigation system. The top tier is for utility (Login, Subscribe), and the second tier is for primary news categories. Use a 1px bottom border to separate it from the content. No "hamburger" menus on desktop; use a "More" dropdown for secondary categories.
- **Buttons:**
  - *Primary:* Solid Deep Maroon or Deep Navy with white text, 4px corner radius.
  - *Secondary:* 1px border of the primary color, no fill, 4px corner radius.
- **Article Cards:** Horizontal layout for secondary news; vertical layout for lead stories. Images should have a subtle 1px inner border to prevent "bleeding" into the white background.
- **Input Fields:** 1px charcoal border, 4px radius. Use *Plus Jakarta Sans* for placeholder text. Labels should be small-cap labels positioned above the field.
- **Chips/Tags:** Rectangular with 2px radius, light gray background (#F4F4F4), and 12px Plus Jakarta Sans bold text.
- **Progressive Disclosure:** Use simple "+" and "-" icons for accordions in the "Live Updates" section, maintaining the thin 1px line weight.