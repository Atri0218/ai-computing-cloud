import { useUserStore } from '@/stores/user'

/**
 * 按钮级权限指令：v-permission="'device:manage'"
 * 无权限时直接从 DOM 移除元素（而不是 disabled）——避免用户通过 DevTools 绕过。
 */
export const permission = {
  mounted(el, binding) {
    const userStore = useUserStore()
    const codes = Array.isArray(binding.value) ? binding.value : [binding.value]
    const allowed = codes.some((code) => userStore.hasPermission(code))
    if (!allowed) {
      el.remove()
    }
  },
}
