/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        navy: { DEFAULT: "#101C32", 900: "#0B1424", 800: "#101C32", 700: "#16264A", 600: "#1E3260" },
        deep: "#183B64",
        teal: { DEFAULT: "#00A99D", 50: "#E6F7F6", 600: "#00877D" },
        ok: "#21A366",
        warn: "#F59E0B",
        bad: "#DC3545",
        canvas: "#F4F7FB",
      },
      fontFamily: { sans: ["Inter", "system-ui", "sans-serif"], mono: ["JetBrains Mono", "ui-monospace", "monospace"] },
      boxShadow: { panel: "0 1px 2px rgba(16,28,50,.06), 0 4px 16px rgba(16,28,50,.06)" },
    },
  },
  plugins: [],
};
