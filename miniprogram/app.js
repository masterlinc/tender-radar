const store = require('./utils/api')

App({
  globalData: {
    session: null
  },
  onLaunch() {
    const s = store.session()
    if (s) this.globalData.session = s
  },
  /** 未登录就去登录页；返回是否可用 */
  ensureLogin() {
    if (store.token()) return true
    wx.reLaunch({ url: '/pages/login/login' })
    return false
  }
})
