import { ElMessage } from 'element-plus'
import { createRouter, createWebHistory } from 'vue-router'

import { useAppStore } from '@/stores/app'
import { useUserStore } from '@/stores/user'

/**
 * 路由表约定（meta）：
 * requiresAuth 是否需要登录；permission 权限码，与后端 t_role_permission 里登记的码一致
 * （码表本身在 app/services/rbac.py），不填表示只需登录；title 用于菜单与面包屑；
 * icon 是 Element Plus 图标组件名；hidden 的页面（详情页、错误页）不进侧边栏。
 *
 * 「哪个角色有哪个码」是数据，不在这里写死：守卫按 userStore.permissions 判断，
 * 那份码表由 ``GET /auth/me`` 下发，管理员在「系统管理 > 角色管理」勾选保存即生效。
 *
 * 纯 JS 工程没有 `declare module 'vue-router'` 那套 meta 类型增强，
 * 字段口径只能写在这里，改 meta 时同步改这段注释。
 */

/** 布局与页面统一懒加载：首屏只下载 Layout + 当前页 chunk */
const AdminLayout = () => import('@/layouts/AdminLayout.vue')

export const routes = [
  {
    path: '/login',
    name: 'Login',
    component: () => import('@/views/LoginView.vue'),
    meta: { title: '登录', requiresAuth: false, hidden: true },
  },
  {
    path: '/403',
    name: 'Forbidden',
    component: () => import('@/views/error/ForbiddenView.vue'),
    meta: { title: '无权限', requiresAuth: true, hidden: true },
  },
  {
    path: '/404',
    name: 'NotFound',
    component: () => import('@/views/error/NotFoundView.vue'),
    meta: { title: '页面不存在', requiresAuth: false, hidden: true },
  },
  {
    path: '/',
    component: AdminLayout,
    redirect: '/dashboard',
    meta: { title: '首页', requiresAuth: true },
    children: [
      {
        path: 'dashboard',
        name: 'Dashboard',
        component: () => import('@/views/dashboard/IndexView.vue'),
        meta: { title: '运营看板', icon: 'DataLine', requiresAuth: true, permission: 'dashboard:view' },
      },
      // ---------- 设备管理 ----------
      {
        path: 'device/list',
        name: 'DeviceList',
        component: () => import('@/views/device/DeviceListView.vue'),
        meta: { title: '设备列表', icon: 'Cpu', requiresAuth: true, permission: 'device:view' },
      },
      {
        path: 'device/rack',
        name: 'DeviceRack',
        component: () => import('@/views/device/RackView.vue'),
        meta: { title: '机柜视图', icon: 'Grid', requiresAuth: true, permission: 'device:view' },
      },
      {
        path: 'device/realtime',
        name: 'DeviceRealtime',
        component: () => import('@/views/device/RealtimeView.vue'),
        meta: { title: '实时状态', icon: 'Odometer', requiresAuth: true, permission: 'device:view' },
      },
      // ---------- 资源池 ----------
      {
        path: 'pool/list',
        name: 'PoolList',
        component: () => import('@/views/pool/PoolListView.vue'),
        meta: { title: '资源池列表', icon: 'Coin', requiresAuth: true, permission: 'pool:view' },
      },
      {
        path: 'pool/quota',
        name: 'PoolQuota',
        component: () => import('@/views/pool/QuotaView.vue'),
        meta: { title: '配额分配', icon: 'Operation', requiresAuth: true, permission: 'pool:manage' },
      },
      {
        path: 'pool/utilization',
        name: 'PoolUtilization',
        component: () => import('@/views/pool/UtilizationView.vue'),
        meta: {
          title: '利用率监控',
          icon: 'TrendCharts',
          requiresAuth: true,
          permission: 'pool:view',
        },
      },
      // ---------- 任务调度 ----------
      {
        path: 'job/submit',
        name: 'JobSubmit',
        component: () => import('@/views/job/JobSubmitView.vue'),
        meta: { title: '任务提交', icon: 'Promotion', requiresAuth: true, permission: 'job:submit' },
      },
      {
        path: 'job/queue',
        name: 'JobQueue',
        component: () => import('@/views/job/JobQueueView.vue'),
        meta: { title: '队列视图', icon: 'Sort', requiresAuth: true, permission: 'job:view' },
      },
      {
        path: 'job/detail',
        name: 'JobDetail',
        component: () => import('@/views/job/JobDetailView.vue'),
        meta: { title: '调度详情', icon: 'Document', requiresAuth: true, permission: 'job:view' },
      },
      // ---------- 绿色能效 ----------
      {
        path: 'energy/pue',
        name: 'EnergyPue',
        component: () => import('@/views/energy/PueView.vue'),
        meta: { title: 'PUE 监控', icon: 'Lightning', requiresAuth: true, permission: 'energy:view' },
      },
      {
        path: 'energy/compare',
        name: 'EnergyCompare',
        component: () => import('@/views/energy/CompareView.vue'),
        meta: {
          title: '能耗对比',
          icon: 'Histogram',
          requiresAuth: true,
          permission: 'energy:view',
        },
      },
      {
        path: 'energy/carbon',
        name: 'EnergyCarbon',
        component: () => import('@/views/energy/CarbonView.vue'),
        meta: {
          title: '碳排核算',
          icon: 'Sunrise',
          requiresAuth: true,
          permission: 'energy:view',
        },
      },
      // ---------- 计费中心 ----------
      {
        path: 'billing/plan',
        name: 'BillingPlan',
        component: () => import('@/views/billing/PlanView.vue'),
        meta: {
          title: '服务套餐',
          icon: 'PriceTag',
          requiresAuth: true,
          permission: 'billing:view',
        },
      },
      {
        path: 'billing/order',
        name: 'BillingOrder',
        component: () => import('@/views/billing/OrderView.vue'),
        meta: {
          title: '订单管理',
          icon: 'Tickets',
          requiresAuth: true,
          permission: 'billing:view',
        },
      },
      {
        path: 'billing/bill',
        name: 'BillingBill',
        component: () => import('@/views/billing/BillView.vue'),
        meta: {
          title: '账单明细',
          icon: 'Wallet',
          requiresAuth: true,
          permission: 'billing:view',
        },
      },
      // ---------- 客户中心 ----------
      {
        path: 'customer/list',
        name: 'CustomerList',
        component: () => import('@/views/customer/CustomerListView.vue'),
        meta: {
          title: '客户列表',
          icon: 'User',
          requiresAuth: true,
          // 页面走 GET /users（含手机号），与后端 system:user:manage 的口径一致；
          // 客户/运维要看的消费数据在「消费概览」「资源用量」里，那些只读账单接口。
          permission: 'system:user:manage',
        },
      },
      {
        path: 'customer/overview',
        name: 'CustomerOverview',
        component: () => import('@/views/customer/OverviewView.vue'),
        meta: {
          title: '消费概览',
          icon: 'DataAnalysis',
          requiresAuth: true,
          permission: 'billing:view',
        },
      },
      {
        path: 'customer/usage',
        name: 'CustomerUsage',
        component: () => import('@/views/customer/UsageView.vue'),
        meta: {
          title: '资源用量',
          icon: 'PieChart',
          requiresAuth: true,
          permission: 'billing:view',
        },
      },
      // ---------- 运行告警 ----------
      {
        path: 'alert/list',
        name: 'AlertList',
        component: () => import('@/views/alert/AlertListView.vue'),
        meta: { title: '告警管理', icon: 'Warning', requiresAuth: true, permission: 'alert:view' },
      },
      // ---------- 智能助手 ----------
      {
        path: 'assistant/chat',
        name: 'AssistantChat',
        component: () => import('@/views/assistant/ChatView.vue'),
        meta: {
          title: '对话助手',
          icon: 'ChatDotRound',
          requiresAuth: true,
          permission: 'chat:use',
        },
      },
      {
        path: 'assistant/agents',
        name: 'AssistantAgents',
        component: () => import('@/views/assistant/AgentView.vue'),
        meta: {
          title: '业务智能体',
          icon: 'MagicStick',
          requiresAuth: true,
          permission: 'chat:use',
        },
      },
      {
        path: 'assistant/platform',
        name: 'AssistantPlatform',
        component: () => import('@/views/assistant/AgentPlatformView.vue'),
        meta: {
          title: '智能体平台',
          icon: 'Tools',
          requiresAuth: true,
          permission: 'system:user:manage',
        },
      },
      // ---------- 知识库管理 ----------
      {
        path: 'knowledge/documents',
        name: 'KnowledgeDocuments',
        component: () => import('@/views/knowledge/DocListView.vue'),
        meta: {
          title: '文档列表',
          icon: 'Collection',
          requiresAuth: true,
          permission: 'kb:view',
        },
      },
      {
        path: 'knowledge/eval',
        name: 'KnowledgeEval',
        component: () => import('@/views/knowledge/EvalView.vue'),
        meta: {
          title: '问答评估',
          icon: 'Aim',
          requiresAuth: true,
          // 与后端对齐：本页读的 GET /kb/evaluate* 只要求 kb:view，
          // 发起跑批（逐题调生成端、按 token 计费、可能覆盖报表文件）才要 kb:manage，
          // 由页面上的「发起评估」按钮表达。整页卡 manage 会让调度员连结果都看不到。
          permission: 'kb:view',
        },
      },
      // ---------- 系统管理 ----------
      {
        path: 'system/user',
        name: 'SystemUser',
        component: () => import('@/views/system/UserView.vue'),
        meta: {
          title: '用户管理',
          icon: 'Avatar',
          requiresAuth: true,
          permission: 'system:user:manage',
        },
      },
      {
        path: 'system/org',
        name: 'SystemOrg',
        component: () => import('@/views/system/OrgView.vue'),
        meta: {
          title: '机构管理',
          icon: 'OfficeBuilding',
          requiresAuth: true,
          permission: 'system:user:manage',
        },
      },
      {
        path: 'system/role',
        name: 'SystemRole',
        component: () => import('@/views/system/RoleView.vue'),
        meta: {
          title: '角色管理',
          icon: 'Key',
          requiresAuth: true,
          permission: 'system:user:manage',
        },
      },
      {
        path: 'system/logs',
        name: 'SystemLogs',
        component: () => import('@/views/system/SystemLogView.vue'),
        meta: {
          title: '日志中心',
          icon: 'Monitor',
          requiresAuth: true,
          permission: 'system:user:manage',
        },
      },
    ],
  },
  // 兜底：未知路径进 404，必须放最后
  { path: '/:pathMatch(.*)*', redirect: '/404' },
]

const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  routes,
  scrollBehavior: () => ({ top: 0 }),
})

/**
 * 全局前置守卫：
 * 1. 无 token 访问需登录页 -> 去登录（带 redirect 回跳）；
 * 2. 已登录访问登录页 -> 去首页；
 * 3. 刷新后 profile 为空 -> 补拉用户信息（权限依赖 role）；
 * 4. 有 token 但无权限 -> 403。
 */
router.beforeEach(async (to) => {
  const userStore = useUserStore()
  const hasToken = Boolean(userStore.token)

  if (to.meta.requiresAuth && !hasToken) {
    ElMessage.warning('请先登录')
    return { name: 'Login', query: { redirect: to.fullPath } }
  }

  if (to.path === '/login' && hasToken) {
    return { path: '/' }
  }

  // localStorage 里那份 profile 是"上一次登录那一刻"的权限快照，而矩阵现在是可以在页面上改的数据：
  // 只认缓存的话，管理员摘掉一个码，对方刷新后照样看得见入口、点进去吃 403。
  // 所以每次页面加载的第一次导航先向 /auth/me 核对一次，之后的导航不再重复这次请求。
  if (hasToken && (!userStore.profile || !userStore.profileVerified)) {
    try {
      await userStore.fetchProfile()
    } catch {
      userStore.logout()
      return { name: 'Login', query: { redirect: to.fullPath } }
    }
  }

  if (to.meta.permission && !userStore.hasPermission(to.meta.permission)) {
    ElMessage.error('当前角色没有访问该页面的权限')
    return { name: 'Forbidden' }
  }

  if (to.meta.title) {
    document.title = `${to.meta.title} · ${import.meta.env.VITE_APP_TITLE}`
  }
  return true
})

/**
 * 换页即清一次全局 loading 记账：
 * 上一页没走完的请求（被路由打断、组件卸载）不该继续把新页面压在遮罩下面。
 * 清的是记账，不是请求本身——请求回来时 endRequest 只会删一个不存在的 id，无副作用。
 */
router.afterEach(() => {
  useAppStore().resetRequests()
})

export default router
