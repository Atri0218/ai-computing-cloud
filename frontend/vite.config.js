import { fileURLToPath, URL } from 'node:url'

import vue from '@vitejs/plugin-vue'
import AutoImport from 'unplugin-auto-import/vite'
import Components from 'unplugin-vue-components/vite'
import { ElementPlusResolver } from 'unplugin-vue-components/resolvers'
import { defineConfig, loadEnv } from 'vite'

/**
 * Vite 配置要点：
 * 1. @ 别名指向 src，避免深层相对路径（../../..）；
 * 2. dev server proxy 把 /api 转发到 FastAPI 8000，从根源消除跨域与 Cookie/Token 差异；
 * 3. unplugin 按需引入 Element Plus，避免全量注册导致首屏包体过大。
 */
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), 'VITE_')

  return {
    plugins: [
      vue(),
      AutoImport({
        imports: ['vue', 'vue-router', 'pinia'],
        resolvers: [ElementPlusResolver()],
        // 纯 JS 工程不需要 .d.ts 产物；开着只会往 src/types 里塞两个没人读的文件
        dts: false,
      }),
      Components({
        resolvers: [ElementPlusResolver()],
        dts: false,
        dirs: ['src/components'], // 业务公共组件同样自动按需引入
      }),
    ],
    resolve: {
      alias: {
        '@': fileURLToPath(new URL('./src', import.meta.url)),
      },
    },
    server: {
      port: 5173,
      // host: true -> 同时监听 127.0.0.1 与 ::1。
      // 只绑 ::1 时会出现"localhost 能开、127.0.0.1 打不开"的怪现象，
      // 且两个 host 的 localStorage 是不同源的，token 不共享，容易引发登录态错乱。
      host: true,
      open: true,
      proxy: {
        // 前端统一请求 /api/v1/**，由 Vite 转发到后端，生产环境由 Nginx 做同样的事
        '/api': {
          target: env.VITE_PROXY_TARGET ?? 'http://127.0.0.1:8000',
          changeOrigin: true,
          // 后端接口前缀与前端一致，无需 rewrite
        },
      },
    },
    build: {
      target: 'es2020',
      chunkSizeWarningLimit: 1500,
      rollupOptions: {
        output: {
          // 按依赖来源分包：echarts（~1MB）单独成块，只有图表页才会下载
          manualChunks(id) {
            if (id.includes('node_modules/echarts') || id.includes('node_modules/zrender')) {
              return 'echarts'
            }
            if (id.includes('node_modules/vue') || id.includes('node_modules/pinia')) {
              return 'vue'
            }
            if (id.includes('node_modules/element-plus')) {
              return 'element'
            }
            return undefined
          },
        },
      },
    },
  }
})
