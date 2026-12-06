/** @type {import('tailwindcss').Config} */
export default {
  content: [
    "./index.html",
    "./src/**/*.{js,ts,jsx,tsx}",
  ],
  prefix: 'kg-', // Use 'kg-' prefix to avoid conflicts with Ant Design
  theme: {
    extend: {
      // Map Ant Design colors to Tailwind theme
      colors: {
        primary: {
          DEFAULT: 'var(--ant-primary-color)',
          hover: 'var(--ant-primary-color-hover)',
        },
        background: {
          DEFAULT: 'var(--ant-background-color)',
          secondary: 'rgba(0, 0, 0, 0.02)',
        },
        border: {
          DEFAULT: 'var(--ant-border-color)',
        },
      },
    },
  },
  plugins: [],
}
