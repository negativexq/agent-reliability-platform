import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  envDir: "../..",
  server: { port: 5173, strictPort: true },
  build: {
    rolldownOptions: {
      output: {
        // Libraries change far less often than app code: keep them in their own long-cached chunks.
        codeSplitting: {
          groups: [
            { name: "react", test: /node_modules[\\/](react|react-dom|react-router|react-router-dom|scheduler)[\\/]/, priority: 20 },
            // Only what the app shell needs everywhere; page-only libraries (forms, validation) stay with their pages.
            { name: "vendor", test: /node_modules[\\/](@tanstack|clsx)[\\/]/, priority: 10 },
          ],
        },
      },
    },
  },
});
