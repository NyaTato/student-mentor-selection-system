/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_APP_TITLE: string
  readonly VITE_APP_ENV: 'development' | 'production'
  readonly VITE_API_V2_BASE_URL: string
}

interface ImportMeta {
  readonly env: ImportMetaEnv
}
