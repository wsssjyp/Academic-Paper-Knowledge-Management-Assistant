import type { Config } from 'tailwindcss'

export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        base: {
          DEFAULT: 'neutral-50',
          muted: 'neutral-100',
          border: 'neutral-200',
        },
        brand: {
          DEFAULT: 'indigo-600',
          soft: 'indigo-50',
        },
        ink: {
          DEFAULT: 'neutral-900',
          muted: 'neutral-500',
        },
        accent: {
          DEFAULT: 'emerald-500',
          soft: 'emerald-50',
        },
      },
    },
  },
  plugins: [],
} satisfies Config
