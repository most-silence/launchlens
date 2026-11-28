/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{js,ts,jsx,tsx}"],
  theme: {
    extend: {
      colors: {
        // 自然有机风主色：深棕（正文/按钮）+ 鼠尾草（强调）
        // primary-600 是主按钮色（深棕），primary-500 是强调色（鼠尾草）
        primary: {
          50: "#f6f2ec",
          100: "#ece4d8",
          200: "#dbcbb6",
          300: "#c0a98d",
          400: "#a08b6c",
          500: "#8b9d77", // sage 强调
          600: "#5c4033", // deep bark 主按钮
          700: "#4a3329",
          800: "#3a2820",
          900: "#2c1e18",
        },
        // 暖棕灰阶：替代原冷灰，覆盖组件里大量 text-gray-* / bg-gray-*
        gray: {
          50: "#faf6f1", // cream 画布
          100: "#f3ede4",
          200: "#e9e0d4", // linen 卡片
          300: "#d9cdbc",
          400: "#b7a894",
          500: "#8c7d6b",
          600: "#6f6152",
          700: "#5c4033", // bark
          800: "#493228",
          900: "#38251d", // 深棕标题
        },
        slate: {
          50: "#faf6f1",
          100: "#f3ede4",
          200: "#e9e0d4",
          300: "#d9cdbc",
          400: "#b7a894",
          500: "#8c7d6b",
          600: "#6f6152",
          700: "#5c4033",
          800: "#493228",
          900: "#38251d",
        },
        // 保留品牌名兼容（渐变改为大地色）
        brand: {
          start: "#d4a373",
          middle: "#c99b78",
          end: "#8b9d77",
          light: "#f3ede4",
          dark: "#5c4033",
        },
      },
      backgroundImage: {
        "gradient-brand": "linear-gradient(120deg, #8b9d77 0%, #5c4033 100%)",
        "gradient-brand-reverse":
          "linear-gradient(300deg, #d4a373 0%, #8b9d77 100%)",
        "gradient-brand-horizontal":
          "linear-gradient(90deg, #d4a373 0%, #c99b78 50%, #8b9d77 100%)",
      },
      // 自然有机风圆角与字体
      borderRadius: {
        card: "32px",
        input: "20px",
      },
      fontFamily: {
        serif: ["Fraunces", "Georgia", "Songti SC", "SimSun", "serif"],
        sans: ["Inter", "-apple-system", "Segoe UI", "PingFang SC", "Microsoft YaHei", "system-ui", "sans-serif"],
      },
    },
  },
  plugins: [require("@tailwindcss/typography")],
};
