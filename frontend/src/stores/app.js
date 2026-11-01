import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

/** 全局 UI 状态：侧边栏折叠、大屏模式、全局 loading */
export const useAppStore = defineStore('app', () => {
  const sidebarCollapsed = ref(false)
  /** 大屏模式：看板页挂载时置位，隐藏侧边栏与 header，把主视觉让给 1920x1080 图表 */
  const screenMode = ref(false)
  /** 进行中的请求数，>0 即显示全局 loading（计数器而非布尔，避免并发请求互相覆盖） */
  const pendingCount = ref(0)

  const isGlobalLoading = computed(() => pendingCount.value > 0)

  function toggleSidebar() {
    sidebarCollapsed.value = !sidebarCollapsed.value
  }

  function setScreenMode(value) {
    screenMode.value = value
  }

  /** 请求开始时调用；必须与 endRequest 成对出现（拦截器 fulfilled/rejected 各一次） */
  function startRequest() {
    pendingCount.value += 1
  }

  function endRequest() {
    if (pendingCount.value > 0) {
      pendingCount.value -= 1
    }
  }

  return {
    sidebarCollapsed,
    screenMode,
    pendingCount,
    isGlobalLoading,
    toggleSidebar,
    setScreenMode,
    startRequest,
    endRequest,
  }
})
