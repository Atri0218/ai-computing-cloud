<script setup>
import { Expand, Fold, FullScreen, SwitchButton } from '@element-plus/icons-vue'
import { ElMessageBox } from 'element-plus'
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { authApi, labelOf, USER_ROLES } from '@/api'
import { useAppStore } from '@/stores/app'
import { useUserStore } from '@/stores/user'

const route = useRoute()
const router = useRouter()
const appStore = useAppStore()
const userStore = useUserStore()

const pageTitle = computed(() => route.meta.title ?? '')
const userName = computed(() => userStore.profile?.real_name ?? userStore.profile?.username ?? '')
// 角色码是英文（与后端一致），展示必须走中文映射，否则页面上直接印着 "admin"
const roleLabel = computed(() => labelOf(USER_ROLES, userStore.role))

async function onLogout() {
  try {
    await ElMessageBox.confirm('确认退出登录？', '提示', { type: 'warning' })
  } catch {
    // 点了取消：ElMessageBox 以 reject 结束，不吞掉就会冒成未捕获异常
    return
  }
  try {
    // 先通知后端作废 token，再清本地态；接口失败（如已过期）也不能拦住退出
    await authApi.logout()
  } catch {
    /* 拦截器已提示，本地照常登出 */
  } finally {
    userStore.logout()
    void router.replace({ name: 'Login' })
  }
}
</script>

<template>
  <div class="header-bar">
    <el-icon class="header-bar__fold" @click="appStore.toggleSidebar()">
      <Fold v-if="!appStore.sidebarCollapsed" />
      <Expand v-else />
    </el-icon>

    <el-breadcrumb separator="/">
      <el-breadcrumb-item>首页</el-breadcrumb-item>
      <el-breadcrumb-item>{{ pageTitle }}</el-breadcrumb-item>
    </el-breadcrumb>

    <div class="header-bar__right">
      <el-tag type="primary" effect="plain">{{ roleLabel }}</el-tag>
      <span class="header-bar__user">{{ userName }}</span>
      <el-icon class="header-bar__action" title="进入大屏" @click="appStore.setScreenMode(true)">
        <FullScreen />
      </el-icon>
      <el-icon class="header-bar__action header-bar__action--danger" title="退出登录" @click="onLogout">
        <SwitchButton />
      </el-icon>
    </div>
  </div>
</template>

<style scoped>
.header-bar {
  display: flex;
  flex: 1;
  gap: var(--acc-gap-base);
  align-items: center;
}

.header-bar__fold {
  font-size: 18px;
  color: var(--acc-text-regular);
  cursor: pointer;
}

.header-bar__right {
  display: flex;
  gap: var(--acc-gap-sm);
  align-items: center;
  margin-left: auto;
}

.header-bar__user {
  color: var(--acc-text-regular);
}

.header-bar__action {
  font-size: 18px;
  color: var(--acc-text-secondary);
  cursor: pointer;
}

.header-bar__action:hover {
  color: var(--acc-color-primary);
}

.header-bar__action--danger:hover {
  color: var(--acc-color-danger);
}
</style>
