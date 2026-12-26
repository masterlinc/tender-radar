const store = require('../../utils/api')
const app = getApp()

Page({
  data: {
    login: '',
    password: '',
    busy: false,
    tip: ''
  },

  onLoad() {
    if (store.token()) wx.reLaunch({ url: '/pages/index/index' })
  },

  onLogin(e) { this.setData({ login: e.detail.value }) },
  onPwd(e) { this.setData({ password: e.detail.value }) },

  submit() {
    const login = (this.data.login || '').trim()
    const password = this.data.password || ''
    if (!login || !password) {
      this.setData({ tip: '请填写账号和密码' })
      return
    }
    this.setData({ busy: true, tip: '' })
    store.api.login(login, password).then((data) => {
      store.saveToken(data.token)
      store.saveSession(data)
      store.saveDept(data.defaultDeptId || (data.capabilities.writeDepts || [])[0] || '')
      app.globalData.session = data
      wx.reLaunch({ url: '/pages/index/index' })
    }).catch((err) => {
      this.setData({ busy: false, tip: err.message || '登录失败' })
    })
  }
})
