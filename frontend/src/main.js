import { createPinia } from 'pinia'
import { createApp } from 'vue'

import App from './App.vue'
import { setupDirectives } from './directives'
import router from './router'
import '@/styles/index.css'

/**
 * ElMessage / ElMessageBox 的样式必须在入口显式引一次。
 *
 * 原因：vite.config.js 的按需引入靠 resolver 注入样式，而 resolver 只认两种来源——
 * 模板里的 <el-xxx> 标签，和由 unplugin-auto-import 自动生成的 import。
 * 这两个组件是在 JS 里 `import { ElMessage } from 'element-plus'` 显式引入的，
 * resolver 看不见，于是弹层拿到 DOM 却拿不到 CSS：实测 .el-message-box 计算背景是
 * rgba(0,0,0,0)、position: static、宽度撑满视口并贴在左上角——就是"透明、不在中间"。
 * 副作用 import 只多带这两个组件的样式，不影响其余组件的按需拆分。
 */
import 'element-plus/es/components/message/style/css'
import 'element-plus/es/components/message-box/style/css'

const app = createApp(App)

// 顺序：pinia 必须先于 router 注册，路由守卫中才能拿到 store
app.use(createPinia())
app.use(router)
// 全局指令：v-permission
setupDirectives(app)
// Element Plus 组件与 ElMessage 等 API 由 unplugin 按需引入（见 vite.config.js），
// 这里不再 app.use(ElementPlus)：全量注册会把按需引入省下的体积原样加回来，
// 而且两套注册机制并存时，谁生效取决于注册顺序，属于埋雷。

app.mount('#app')
