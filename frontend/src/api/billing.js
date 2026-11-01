import { http } from './request'

/** 计费中心：套餐、订单、账单 */
export const billingApi = {
  plans() {
    return http.get('/billing/plans')
  },
  /** 价目由管理员维护：POST / PATCH /billing/plans/{id}（权限码 billing:manage） */
  createPlan(payload) {
    return http.post('/billing/plans', payload)
  },
  updatePlan(id, payload) {
    return http.patch(`/billing/plans/${id}`, payload)
  },
  removePlan(id) {
    return http.delete(`/billing/plans/${id}`)
  },
  orders(params) {
    return http.get('/billing/orders', params)
  },
  createOrder(payload) {
    return http.post('/billing/orders', payload)
  },
  /** 订单状态流转：unpaid -> paid -> settled（后端 PATCH /billing/orders/{id}） */
  updateOrder(id, payload) {
    return http.patch(`/billing/orders/${id}`, payload)
  },
  summary(customerId) {
    return http.get('/billing/summary', { customer_id: customerId })
  },
  /** 设计文档 3.2：GET /billing/statements，返回可对账的账单行 + 区间合计 */
  statements(params) {
    return http.get('/billing/statements', params)
  },
  /**
   * 客户钱包：余额、流水、充值。
   * 三个读接口都按 customer_scope 锁到本人，后台角色必须传 customerId，否则后端 422。
   */
  wallet(customerId) {
    return http.get('/billing/wallet', { customer_id: customerId })
  },
  walletTransactions(params) {
    return http.get('/billing/wallet/transactions', params)
  },
  /** 充值是系统内模拟入账（权限码 billing:pay），不接支付网关 */
  recharge(payload) {
    return http.post('/billing/wallet/recharge', payload)
  },
  /** 客户自助支付：从本人余额扣这张单的金额（权限码 billing:pay） */
  payOrder(orderId) {
    return http.post(`/billing/orders/${orderId}/pay`)
  },
}
