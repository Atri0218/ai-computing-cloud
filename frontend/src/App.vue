<script setup>
import zhCn from 'element-plus/es/locale/lang/zh-cn'

import { useAppStore } from '@/stores/app'

/**
 * 根组件只做路由出口 + 全局 loading 遮罩。
 * loading 由 axios 拦截器的请求计数器驱动（见 src/api/request.js），
 * 与 v-loading 的区别是：遮罩在最上层，且不阻塞路由切换。
 *
 * 中文文案走 el-config-provider：按需引入之后没有全局注册，
 * locale 只能由 provider 下发（app.use(ElementPlus, { locale }) 已经不适用）。
 */
const appStore = useAppStore()
</script>

<template>
  <el-config-provider :locale="zhCn">
    <router-view />

    <div
      v-loading="appStore.isGlobalLoading"
      class="app__loading"
      element-loading-text="加载中..."
    />
  </el-config-provider>
</template>

<style scoped>
/* 挂一个不可见的 loading 宿主元素：v-loading 会以它为基准全屏遮罩 */
.app__loading {
  position: fixed;
  inset: 0;
  z-index: 3000;
  pointer-events: none;
}

/* 遮罩只当指示灯：绝不接管点击。
   这块宿主铺的是整个视口（含左侧菜单），一旦让遮罩 pointer-events:auto，
   任何一条没正常收尾的请求都会把侧边栏一起盖住，用户看到的就是"点哪都不跳转"。
   需要防重复提交的按钮各自有 :loading，不靠这层全屏遮罩。 */
.app__loading :deep(.el-loading-mask) {
  pointer-events: none;
}
</style>
