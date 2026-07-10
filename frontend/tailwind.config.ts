import type { Config } from "tailwindcss";
import animate from "tailwindcss-animate";

// Token -> utility mapping only. Every value below is a CSS custom property
// reference into src/globals.css (the single source of truth per DESIGN.md
// §2-4). No raw hex/px/font/ms literals here (DESIGN.md hard rule #1).
export default {
  darkMode: ["class"],
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    // Tailwind's screens are consumed inside @media queries at build time,
    // which cannot reference CSS custom properties (browsers don't resolve
    // var() there). These three numbers are the one necessary exception to
    // "values only in globals.css" and mirror DESIGN.md §4 (--bp-md/lg/xl)
    // verbatim — keep them in sync by hand if the token table changes.
    screens: {
      md: "768px",
      lg: "1024px",
      xl: "1440px",
    },
    extend: {
      colors: {
        background: "var(--background)",
        foreground: "var(--foreground)",
        surface: {
          DEFAULT: "var(--surface)",
          raised: "var(--surface-raised)",
          overlay: "var(--surface-overlay)",
        },
        border: {
          DEFAULT: "var(--border)",
          strong: "var(--border-strong)",
        },
        muted: {
          foreground: "var(--muted-foreground)",
        },
        faint: {
          foreground: "var(--faint-foreground)",
        },
        accent: {
          DEFAULT: "var(--accent)",
          hover: "var(--accent-hover)",
          foreground: "var(--accent-foreground)",
          muted: "var(--accent-muted)",
        },
        danger: {
          DEFAULT: "var(--danger)",
          muted: "var(--danger-muted)",
        },
        warning: {
          DEFAULT: "var(--warning)",
          muted: "var(--warning-muted)",
        },
        info: "var(--info)",
        neutral: "var(--neutral)",
        "focus-ring": "var(--focus-ring)",
        scrim: "var(--scrim)",
        lat: {
          fast: "var(--lat-fast)",
          mid: "var(--lat-mid)",
          slow: "var(--lat-slow)",
        },
      },
      fontFamily: {
        sans: "var(--font-sans)",
        mono: "var(--font-mono)",
      },
      fontSize: {
        display: [
          "var(--text-display-size)",
          { lineHeight: "var(--text-display-lh)", fontWeight: "var(--text-display-weight)" },
        ],
        title: [
          "var(--text-title-size)",
          { lineHeight: "var(--text-title-lh)", fontWeight: "var(--text-title-weight)" },
        ],
        body: [
          "var(--text-body-size)",
          { lineHeight: "var(--text-body-lh)", fontWeight: "var(--text-body-weight)" },
        ],
        label: [
          "var(--text-label-size)",
          { lineHeight: "var(--text-label-lh)", fontWeight: "var(--text-label-weight)" },
        ],
        "data-mono": [
          "var(--text-mono-size)",
          { lineHeight: "var(--text-mono-lh)", fontWeight: "var(--text-mono-weight)" },
        ],
        caption: [
          "var(--text-caption-size)",
          { lineHeight: "var(--text-caption-lh)", fontWeight: "var(--text-caption-weight)" },
        ],
      },
      spacing: {
        "1": "var(--space-1)",
        "2": "var(--space-2)",
        "3": "var(--space-3)",
        "4": "var(--space-4)",
        "5": "var(--space-5)",
        "6": "var(--space-6)",
        "8": "var(--space-8)",
      },
      width: {
        sidebar: "var(--sidebar-w)",
        "measure-form": "var(--measure-form)",
      },
      maxWidth: {
        "measure-form": "var(--measure-form)",
      },
      height: {
        row: "var(--row-h)",
        bar: "var(--bar-h)",
        touch: "var(--touch-target)",
      },
      minHeight: {
        touch: "var(--touch-target)",
      },
      minWidth: {
        touch: "var(--touch-target)",
      },
      borderRadius: {
        sm: "var(--radius-sm)",
        md: "var(--radius-md)",
        lg: "var(--radius-lg)",
      },
      boxShadow: {
        popover: "var(--shadow-popover)",
        modal: "var(--shadow-modal)",
      },
      transitionDuration: {
        fast: "var(--dur-fast)",
        base: "var(--dur-base)",
        modal: "var(--dur-modal)",
        toast: "var(--dur-toast)",
        wire: "var(--dur-wire)",
      },
      transitionTimingFunction: {
        out: "var(--ease-out)",
        in: "var(--ease-in)",
      },
      ringColor: {
        DEFAULT: "var(--focus-ring)",
      },
      ringOffsetColor: {
        DEFAULT: "var(--background)",
      },
    },
  },
  plugins: [animate],
} satisfies Config;
