import { computed } from 'vue'

import { useUserStore } from '@/stores/user'

/**
 * 权限组合式函数：组件内做细粒度判断（表格列、按钮显隐）。
 * 与 v-permission 指令互补：指令管“直接移除”，这里管“逻辑分支”。
 */
export function usePermission() {
  const userStore = useUserStore()

  const permissions = computed(() => userStore.permissions)
  const has = (code) => userStore.hasPermission(code)
  const hasAny = (codes) => codes.some((code) => userStore.hasPermission(code))

  return { permissions, has, hasAny }
}
