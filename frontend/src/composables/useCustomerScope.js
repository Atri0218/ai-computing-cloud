import { computed } from 'vue'

import { useUserStore } from '@/stores/user'

/**
 * 客户视角的数据范围。
 *
 * 后端 customer_scope 会把 role=customer 的账单/任务查询强制锁到本人，
 * 所以客户角色再显示一个"客户筛选"下拉毫无意义（选了也无效），
 * 反而会多打一次 /users/customer-options。
 */
export function useCustomerScope() {
  const userStore = useUserStore()

  const isCustomer = computed(() => userStore.role === 'customer')
  const selfId = computed(() => userStore.profile?.id ?? null)
  const selfName = computed(() => {
    const profile = userStore.profile
    return profile ? profile.real_name || profile.username : '-'
  })
  const canPickCustomer = computed(() => !isCustomer.value)

  return { isCustomer, selfId, selfName, canPickCustomer }
}
