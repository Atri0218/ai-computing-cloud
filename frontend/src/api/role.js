import { http } from './request'

/**
 * 系统管理：角色权限矩阵。
 *
 * 矩阵存在后端 t_role_permission 里，GET 一次回齐「码表 + 每个角色的勾选」，
 * 保存按角色整体替换（PUT），不是增量：页面上那一列勾选的最终状态就是该角色的权限。
 * 改动不需要重启，下一个请求就按新矩阵鉴权。
 */
export const roleApi = {
  matrix() {
    return http.get('/roles/permissions')
  },
  replacePermissions(role, codes) {
    return http.put(`/roles/${role}/permissions`, { codes })
  },
}
