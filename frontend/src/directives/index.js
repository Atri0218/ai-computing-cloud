import { permission } from './permission'

/** 集中注册全局指令（在 main.js 中调用） */
export function setupDirectives(app) {
  app.directive('permission', permission)
}
