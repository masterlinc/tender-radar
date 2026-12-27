const store = require('../../utils/api')
const app = getApp()

const KIND = { document: '获取文件', signup: '报名', visit: '踏勘', visit_followup: '回访', deposit: '保证金', submit: '递交', need: '需求时间', other: '其他' }
const STATE = { open: '跟进中', assessing: '评估中', registered: '已报名', submitted: '已递交', won: '中标', lost: '未中', result: '结果' }

function money(fen) {
  if (!fen && fen !== 0) return ''
  const yuan = fen / 100
  if (yuan >= 10000) return (yuan / 10000).toFixed(yuan >= 100000 ? 0 : 1) + ' 万'
  return yuan.toFixed(0) + ' 元'
}

function day(iso) {
  if (!iso) return ''
  const m = String(iso).match(/^(\d{4})-(\d{2})-(\d{2})/)
  if (m) {
    const d0 = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]))
    const today = new Date()
    const diff = Math.round((d0 - new Date(today.getFullYear(), today.getMonth(), today.getDate())) / 86400000)
    if (diff === 0) return '今天'
    if (diff === 1) return '明天'
    if (diff > 1) return diff + ' 天后'
    return '已逾期 ' + (-diff) + ' 天'
  }
  const d = new Date(iso)
  if (isNaN(d.getTime())) return ''
  const today = new Date()
  const diff = Math.round((new Date(d.getFullYear(), d.getMonth(), d.getDate()) -
    new Date(today.getFullYear(), today.getMonth(), today.getDate())) / 86400000)
  if (diff === 0) return '今天'
  if (diff === 1) return '明天'
  if (diff > 1) return diff + ' 天后'
  return '已逾期 ' + (-diff) + ' 天'
}

// 首屏缓存：小程序冷启动时，从云函数拉数据要 1-4 秒。
// 先把上次的数据立刻画出来，再静默刷新，用户就不用盯着空白等。
const CACHE = 'radar_home_cache|'

function cacheKey(dept) {
  const s = store.session() || {}
  const who = s.userId || s.login || s.display || 'me'
  return CACHE + who + '|' + (dept || '')
}

function readCache(dept) {
  try {
    const v = wx.getStorageSync(cacheKey(dept))
    if (v && v.data) return v
  } catch (e) { /* 存储坏了就当没缓存 */ }
  return null
}

function writeCache(dept, data) {
  try {
    wx.setStorageSync(cacheKey(dept), { at: Date.now(), data: data })
  } catch (e) { /* 存不下不影响使用 */ }
}

function hhmm(ts) {
  const d = new Date(ts)
  const p2 = function (n) { return n < 10 ? '0' + n : '' + n }
  return p2(d.getHours()) + ':' + p2(d.getMinutes())
}

Page({
  data: {
    loading: true,
    error: '',
    user: {},
    team: '',
    dept: {},
    departments: [],
    todos: [],
    leads: [],
    todayLabel: '',
    stale: false,      // 正在显示的是上次缓存，后面还在刷新
    cacheAt: ''
  },

  onShow() {
    if (!store.token()) {
      wx.reLaunch({ url: '/pages/login/login' })
      return
    }
    // 冷启动第一次进来：先秒开上次的数据，再去后台刷新
    const dept = store.deptId()
    if (!this.data.todos.length && !this.data.leads.length) {
      const cached = readCache(dept)
      if (cached) {
        this.render(cached.data)
        this.setData({ stale: true, cacheAt: hhmm(cached.at), loading: false })
      }
    }
    // 刚从别的页切回来（8 秒内）就别再发一次请求，数据本来就是刚才的
    if (this._lastLoadAt && Date.now() - this._lastLoadAt < 8000) return
    this.load()
  },

  // 把接口数据（或缓存里的同一份数据）画到页面上
  render(data) {
    const todos = (data.todos || []).map((t) => Object.assign({}, t, {
      when: t.dueAt ? day(t.dueAt) : '今天',
      tag: t.kind === 'milestone' ? (KIND[t.sub] || '节点') : '回访'
    }))
    const leads = (data.leads || []).map((l) => Object.assign({}, l, {
      amount: money(l.amountFen),
      next: l.nextDueAt
        ? day(l.nextDueAt) + ' · ' + (KIND[l.nextKind] || '节点') + (l.nextState === 'candidate' ? '（待确认）' : '')
        : '待定节点',
      stateText: STATE[l.state] || l.state
    }))
    const departments = data.departments || []
    if (departments.length && !departments.find((d) => d.id === store.deptId())) {
      store.saveDept(departments[0].id)
    }
    const s = store.session() || {}
    this.setData({
      loading: false,
      user: data.user || {},
      dept: data.dept || {},
      departments: departments,
      todos: todos,
      leads: leads,
      team: s.team || '',
      todayLabel: new Date().getMonth() + 1 + '月' + new Date().getDate() + '日'
    })
  },

  load() {
    this._lastLoadAt = Date.now()
    const dept = store.deptId()
    this.setData({ error: '' })
    // 已经有内容（缓存或上次结果）就别再显示"加载中"，避免白屏闪烁
    if (!this.data.todos.length && !this.data.leads.length) {
      this.setData({ loading: true })
    }
    return store.api.home(dept).then((data) => {
      this.render(data)
      writeCache(store.deptId() || dept, data)
      this.setData({ stale: false, cacheAt: hhmm(Date.now()) })
    }).catch((err) => {
      const has = this.data.todos.length || this.data.leads.length
      this.setData({
        loading: false,
        error: err.message || '加载失败',
        // 有缓存就先让用户看缓存，别把页面清空
        stale: has ? true : false,
        cacheAt: has ? this.data.cacheAt : ''
      })
    })
  },

  onPullDownRefresh() {
    this.load()
    wx.stopPullDownRefresh()
  },

  pickDept(e) {
    const d = this.data.departments[e.detail.value]
    if (!d) return
    store.saveDept(d.id)
    this.load()
  },

  goCapture() {
    wx.navigateTo({ url: '/pages/capture/capture' })
  },

  // 待办里两种：节点（有项目）和回访（只有客户，没有项目）
  // 回访以前也走 openLead，拼出 ?id=undefined，后端必然 404
  openTodo(e) {
    const d = e.currentTarget.dataset
    if (d.kind === 'milestone' && d.id && d.id !== 'undefined') {
      wx.navigateTo({ url: '/pages/lead/lead?id=' + d.id })
      return
    }
    wx.showModal({
      title: d.label || '回访',
      content: (d.sub || '回访') + '\n\n这是客户回访提醒，不挂在具体项目上。',
      showCancel: false,
      confirmText: '知道了'
    })
  },

  openLead(e) {
    const id = e.currentTarget.dataset.id
    if (!id || id === 'undefined' || id === 'null') {
      wx.showToast({ title: '这条没有关联项目', icon: 'none' })
      return
    }
    wx.navigateTo({ url: '/pages/lead/lead?id=' + id })
  },

  openCapture() {
    wx.navigateTo({ url: '/pages/capture/capture' })
  }
})
