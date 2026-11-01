<script setup>
import { Close } from '@element-plus/icons-vue'
import { computed } from 'vue'

import { useAppStore } from '@/stores/app'
import HeaderBar from './components/HeaderBar.vue'
import SideMenu from './components/SideMenu.vue'

const appStore = useAppStore()

// 折叠后只留图标列，宽度由 token 控制；大屏模式下整条侧栏与 header 让位给图表
const asideWidth = computed(() =>
  appStore.sidebarCollapsed ? 'var(--acc-sidebar-width-collapsed)' : 'var(--acc-sidebar-width)',
)
</script>

<template>
  <el-container class="layout">
    <el-aside v-show="!appStore.screenMode" :width="asideWidth" class="layout__aside">
      <SideMenu />
    </el-aside>

    <el-container>
      <el-header v-show="!appStore.screenMode" class="layout__header">
        <HeaderBar />
      </el-header>
      <el-main class="layout__main">
        <!-- 业务页面出口：所有子路由都渲染在这里 -->
        <router-view v-slot="{ Component }">
          <transition name="fade-slide" mode="out-in">
            <component :is="Component" />
          </transition>
        </router-view>
      </el-main>
    </el-container>

    <!-- 大屏模式下顶栏整个被隐藏，退出按钮必须独立悬浮在页面上，否则用户无法返回 -->
    <el-button v-if="appStore.screenMode" class="layout__exit" type="primary" round @click="appStore.setScreenMode(false)">
      <el-icon><Close /></el-icon>
      退出大屏
    </el-button>
  </el-container>
</template>

<style scoped>
.layout {
  height: 100vh;
}

.layout__aside {
  overflow: hidden;
  background-color: var(--acc-bg-card);
  border-right: 1px solid var(--acc-border-color);
  transition: width 0.2s ease;
}

.layout__header {
  display: flex;
  align-items: center;
  height: var(--acc-header-height);
  padding: 0 var(--acc-gap-base);
  background-color: var(--acc-bg-card);
  border-bottom: 1px solid var(--acc-border-color);
}

.layout__main {
  padding: var(--acc-gap-base);
  background-color: var(--acc-bg-layout);
}

.layout__exit {
  position: fixed;
  top: var(--acc-gap-base);
  right: var(--acc-gap-base);
  z-index: 2000;
}

/* 路由切换过渡：out-in 避免两个页面同时占位导致跳动 */
.fade-slide-enter-active,
.fade-slide-leave-active {
  transition: opacity 0.18s ease, transform 0.18s ease;
}

.fade-slide-enter-from {
  opacity: 0;
  transform: translateY(8px);
}

.fade-slide-leave-to {
  opacity: 0;
}
</style>
