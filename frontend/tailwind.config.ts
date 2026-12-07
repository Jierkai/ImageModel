import type { Config } from 'tailwindcss';

export default {
  content: ['./index.html', './src/**/*.{vue,ts,js}'],
  theme: {
    extend: {
      colors: {
        gis: {
          bg: '#0b101b',
          panel: '#111827',
          surface: '#1a2335',
          border: '#273349',
          accent: '#38bdf8',
          ndsm: '#22c55e',
          fallback: '#f59e0b',
          manual: '#3b82f6',
        },
      },
    },
  },
  plugins: [],
} satisfies Config;
