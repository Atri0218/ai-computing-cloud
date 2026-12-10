import { defineStore } from 'pinia'
import { computed, reactive, ref } from 'vue'

/**
 * 全局 loading 兜底时长：axios 自己 20s 超时，正常请求不可能比这更久。
 * 留 25s 是为了让"请求已经结束但 endRequest 没被调到"这种漏减，
 * 最多只影响 25 秒，而不是把整个界面永久锁死（之前就是这么假死的）。
 */
const WATCHDOG_MS = 25_000

/** 全局 UI 状态：侧边栏折叠、大屏模式、全局 loading */
export const useAppStore = defineStore('app', () => {
  const sidebarCollapsed = ref(false)
  /** 大屏模式：看板页挂载时置位，隐藏侧边栏与 header，把主视觉让给 1920x1080 图表 */
  const screenMode = ref(false)
  /**
   * 进行中的请求 id 集合。
   *
   * 原先是一个纯计数器（+1 / -1），只要有一次 endRequest 没配对上（请求被路由切换
   * 打断、401 续期重放、组件卸载时 abort），计数就永久 ≥1，那层铺满全屏的遮罩
   * 会一直盖着侧边栏，表现是"点哪都不跳转、只能刷新"。改成按请求 id 记账之后，
   * 每次 start/end 都是幂等的，重复 end 也不会把别人的请求一起抹掉。
   */
  const pending = reactive(new Set())
  /** 每个请求的兜底定时器，不进响应式（只是清理用） */
  const watchdogs = new Map()

  const pendingCount = computed(() => pending.size)
  const isGlobalLoading = computed(() => pending.size > 0)

  function toggleSidebar() {
    sidebarCollapsed.value = !sidebarCollapsed.value
  }

  function setScreenMode(value) {
    screenMode.value = value
  }

  /** 请求开始时调用；id 由 request.js 分配，必须与 endRequest(id) 成对出现 */
  function startRequest(id = Symbol('request')) {
    pending.add(id)
    const timer = setTimeout(() => {
      // 走到这里说明这条请求的收尾丢了：主动摘掉，别让它把界面锁死
      pending.delete(id)
      watchdogs.delete(id)
    }, WATCHDOG_MS)
    watchdogs.set(id, timer)
    return id
  }

  function endRequest(id) {
    const timer = watchdogs.get(id)
    if (timer) {
      clearTimeout(timer)
      watchdogs.delete(id)
    }
    if (id !== undefined) pending.delete(id)
  }

  /** 页面级兜底：路由切换时清空，避免上一页没走完的请求拖住新页面 */
  function resetRequests() {
    watchdogs.forEach((timer) => clearTimeout(timer))
    watchdogs.clear()
    pending.clear()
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
    resetRequests,
  }
})
