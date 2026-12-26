const store = require('../../utils/api')

const STATE = {
  open: '跟进中', assessing: '评估中', registered: '已报名', submitted: '已递交',
  won: '中标', lost: '未中', result: '结果', intel: '信息'
}
const KIND = { document: '获取文件', signup: '报名', visit: '踏勘', visit_followup: '回访', deposit: '保证金', submit: '递交', need: '需求时间', other: '其他' }

function money(fen) {
  if (!fen && fen !== 0) return ''
  const yuan = fen / 100
  if (yuan >= 10000) return (yuan / 10000).toFixed(yuan >= 100000 ? 0 : 1) + ' 万'
  return yuan.toFixed(0) + ' 元'
}

function day(iso) {
  if (!iso) return ''
  const d = new Date(iso)
  if (isNaN(d.getTime())) return ''
  return (d.getFullYear() + '').slice(2) + '/' + (d.getMonth() + 1) + '/' + d.getDate()
}

Page({
  data: { loading: true, error: '', p: {}, milestones: [], activities: [], amount: '', nextLabel: '' },

  onLoad(query) {
    this.id = query.id
    this.loaded = false
    this.load()
  },

  // 从“记进展”回来时重新拉一次，不然看到的还是进来那一刻的旧数据
  onShow() {
    if (this.id && this.loaded) this.load()
  },

  load() {
    const self = this
    this.setData({ loading: true, error: '' })
    store.api.project(this.id).then((p) => {
      self.loaded = true
      self.setData({
        loading: false,
        p: Object.assign({}, p, { stateText: STATE[p.state] || p.state }),
        amount: money(p.amountFen),
        activities: (p.activities || []).map((a) => ({
          id: a.id, body: a.body, actor: a.actor || '',
          when: (a.at || '').slice(5, 16).replace('T', ' ')
        })),
        milestones: (p.milestones || []).map((m) => ({
          id: m.id, label: KIND[m.kind] || m.label || m.kind,
          when: day(m.dueAt) || '待定',
          stateText: m.state === 'confirmed' ? '已确认' : m.state === 'done' ? '已完成' : '待确认',
          done: m.state === 'done'
        }))
      })
    }).catch((err) => {
      self.loaded = true
      self.setData({ loading: false, error: err.message || '打不开' })
    })
  },

  goCapture() {
    wx.navigateTo({ url: '/pages/capture/capture?projectId=' + this.id })
  },

  callPhone() {
    const phone = this.data.p && this.data.p.contactPhone
    if (!phone) return wx.showToast({ title: '没有电话', icon: 'none' })
    wx.makePhoneCall({ phoneNumber: phone })
  }
})
