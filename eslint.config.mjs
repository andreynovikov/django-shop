import nextCoreWebVitals from "eslint-config-next/core-web-vitals"
import nextTypescript from "eslint-config-next/typescript"
import tanstackQuery from "@tanstack/eslint-plugin-query"

const eslintConfig = [
  ...nextCoreWebVitals,
  ...nextTypescript,
  ...tanstackQuery.configs["flat/recommended"],
  {
    rules: {
      "react-hooks/exhaustive-deps": "warn",
      // Its Russian locale comes with it, and only the pages that use it load it (see the module)
      "no-restricted-imports": ["error", {
        paths: [{ name: "moment", message: "Import moment from '@/lib/moment'." }],
      }],
    },
  },
  {
    files: ["src/lib/moment.ts"],
    rules: { "no-restricted-imports": "off" },
  },
  {
    ignores: [
      "**/vendor/*",
    ],
  },
  {
    settings: {
      react: { version: "19" },
    },
  },
]

export default eslintConfig