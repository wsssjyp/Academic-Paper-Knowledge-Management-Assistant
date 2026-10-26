import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./app/**/*.{ts,tsx}", "./components/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        slate: {
          50: "#fafafa", 100: "#f2f3f3", 200: "#e7e8e8",
          300: "#d2d5d5", 400: "#687070", 500: "#626969",
          600: "#505757", 700: "#3d4444", 800: "#282e2e",
          900: "#1c2222", 950: "#121717",
        },
      },
      fontSize: { xs: ["0.8125rem", { lineHeight: "1.25rem" }] },
    },
  },
  plugins: [],
};

export default config;

