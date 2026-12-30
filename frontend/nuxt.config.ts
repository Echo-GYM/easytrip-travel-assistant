// Nuxt3 配置：后端地址走环境变量，部署时改 NUXT_PUBLIC_API_BASE 即可
export default defineNuxtConfig({
  devtools: { enabled: false },
  runtimeConfig: {
    public: {
      apiBase: process.env.NUXT_PUBLIC_API_BASE || 'http://127.0.0.1:8000'
    }
  },
  app: {
    head: {
      title: 'EasyTrip 轻量行程助手',
      meta: [{ name: 'viewport', content: 'width=device-width, initial-scale=1' }]
    }
  }
})