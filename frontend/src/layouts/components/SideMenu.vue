<script setup>
import {
  Aim,
  Avatar,
  ChatDotRound,
  Coin,
  Collection,
  Cpu,
  DataAnalysis,
  DataLine,
  Document,
  Grid,
  Histogram,
  Key,
  Lightning,
  MagicStick,
  Monitor,
  Odometer,
  OfficeBuilding,
  Operation,
  PieChart,
  PriceTag,
  Promotion,
  Sort,
  Sunrise,
  Tickets,
  Tools,
  TrendCharts,
  User,
  Wallet,
  Warning,
} from '@element-plus/icons-vue'
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { routes } from '@/router'
import { useUserStore } from '@/stores/user'

/**
 * 菜单由路由 meta 驱动（单一数据源）：
 * 新增页面只需在 router/index.js 加一条记录，菜单自动出现，无需再维护一份菜单配置。
 * meta.icon 存的是 Element Plus 图标名，这里显式建映射表——
 * 按需引入的项目里字符串名不会被自动解析成组件，直接 :is="'Cpu'" 只会渲染空标签。
 */
const MENU_ICONS = {
  Aim,
  Avatar,
  ChatDotRound,
  Coin,
  Collection,
  Cpu,
  DataAnalysis,
  DataLine,
  Document,
  Grid,
  Histogram,
  Key,
  Lightning,
  MagicStick,
  Monitor,
  Odometer,
  OfficeBuilding,
  Operation,
  PieChart,
  PriceTag,
  Promotion,
  Sort,
  Sunrise,
  Tickets,
  Tools,
  TrendCharts,
  User,
  Wallet,
  Warning,
}
const route = useRoute()
const router = useRouter()
const userStore = useUserStore()

/** 路由第一段 -> 菜单分组标题；漏配会直接印出英文段名，新增模块时必须同步这里 */
const GROUP_TITLES = {
  dashboard: '运营看板',
  device: '设备管理',
  pool: '资源池',
  job: '任务调度',
  energy: '绿色能效',
  billing: '计费中心',
  customer: '客户中心',
  alert: '运行告警',
  assistant: '智能助手',
  knowledge: '知识库管理',
  system: '系统管理',
}

/** 取布局路由的 children 作为菜单来源 */
const rawChildren = computed(() => routes.find((item) => item.path === '/')?.children ?? [])

/** 按模块（路径第一段）分组，生成 el-menu 的 sub-menu */
const menuGroups = computed(() => {
  const groupMap = new Map()
  rawChildren.value
    .filter((item) => !item.meta?.hidden && userStore.hasPermission(item.meta?.permission))
    .forEach((item) => {
      const segment = String(item.path).split('/')[0]
      const group = groupMap.get(segment) ?? []
      group.push({
        path: `/${String(item.path)}`,
        title: item.meta?.title ?? String(item.name),
        icon: item.meta?.icon,
      })
      groupMap.set(segment, group)
    })

  return [...groupMap.entries()].map(([segment, items]) => ({
    title: GROUP_TITLES[segment] ?? segment,
    items,
  }))
})

const activePath = computed(() => route.path)

function onSelect(path) {
  void router.push(path)
}
</script>

<template>
  <div class="side-menu">
    <div class="side-menu__logo">
      <span class="side-menu__logo-text">智算云</span>
    </div>

    <el-scrollbar>
      <el-menu :default-active="activePath" unique-opened @select="onSelect">
        <el-sub-menu v-for="group in menuGroups" :key="group.title" :index="group.title">
          <template #title>
            <span>{{ group.title }}</span>
          </template>
          <el-menu-item v-for="item in group.items" :key="item.path" :index="item.path">
            <el-icon v-if="MENU_ICONS[item.icon]">
              <component :is="MENU_ICONS[item.icon]" />
            </el-icon>
            <span>{{ item.title }}</span>
          </el-menu-item>
        </el-sub-menu>
      </el-menu>
    </el-scrollbar>
  </div>
</template>

<style scoped>
.side-menu {
  display: flex;
  flex-direction: column;
  height: 100%;
}

.side-menu__logo {
  display: flex;
  align-items: center;
  height: var(--acc-header-height);
  padding: 0 var(--acc-gap-base);
  border-bottom: 1px solid var(--acc-border-color);
}

.side-menu__logo-text {
  font-size: 18px;
  font-weight: 600;
  color: var(--acc-color-primary);
  white-space: nowrap;
}

:deep(.el-menu) {
  border-right: none;
}
</style>
