/**
 * 小程序页面逻辑联调测试（真打线上接口，不走微信）。
 *
 * 目的：验证「手机端看到的就是这些数据」——页面 onShow/onLoad 不报错、
 * wxml 要的字段都有值、待办与线索能点开。跑法：
 *   node tests/miniprogram/run_pages.js [账号] [口令]
 */
const path = require('path')
const https = require('https')

const MP = path.resolve(__dirname, '../../miniprogram')
const ACCOUNT = process.argv[2] || 'admin'
const PASSWORD = process.argv[3] || 'Admin2026!'

const mem = {}
const events = []
let pages = {}

global.wx = {
  getStorageSync: (k) => (mem[k] === undefined ? '' : mem[k]),
  setStorageSync: (k, v) => { mem[k] = v },
  removeStorageSync: (k) => { delete mem[k] },
  request(opt) {
    const u = new URL(opt.url)
    const isGet = (opt.method || 'GET') === 'GET'
    const body = isGet || !opt.data ? null : JSON.stringify(opt.data)
    const req = https.request({
      hostname: u.hostname, path: u.pathname + u.search, method: opt.method || 'GET',
      headers: Object.assign({ 'content-type': 'application/json' }, opt.header || {})
    }, (res) => {
      let buf = ''
      res.on('data', (c) => { buf += c })
      res.on('end', () => {
        let data = buf
        try { data = JSON.parse(buf) } catch (e) { /* 非 JSON 原样返回 */ }
        opt.success && opt.success({ statusCode: res.statusCode, data })
      })
    })
    req.on('error', (e) => opt.fail && opt.fail({ errMsg: String(e) }))
    if (body) req.write(body)
    req.end()
  },
  uploadFile(opt) {
    // 页面测试不真录音：直接回一个可识别的失败，确认页面会走错误分支而不是崩
    setTimeout(() => opt.fail && opt.fail({ errMsg: 'mock: 不测真实上传' }), 10)
  },
  getRecorderManager() {
    return { onStart() {}, onStop() {}, onError() {}, onPause() {}, onResume() {}, start() {}, stop() {}, pause() {}, resume() {} }
  },
  reLaunch(o) { events.push(['reLaunch', o.url]) },
  redirectTo(o) { events.push(['redirectTo', o.url]) },
  navigateTo(o) { events.push(['navigateTo', o.url]) },
  navigateBack() { events.push(['navigateBack']) },
  showToast(o) { events.push(['toast', o.title]) },
  showModal(o) { events.push(['modal', o.title, o.content]) },
  stopPullDownRefresh() {},
  authorize(o) { o.success && o.success({}) },
  getSetting(o) { o.success && o.success({ authSetting: { 'scope.record': true } }) },
  openSetting(o) { o.success && o.success({}) },
  setNavigationBarTitle() {},
  makePhoneCall(o) { events.push(['call', o.phoneNumber]) },
  vibrateShort() {}
}
global.Page = (cfg) => { pages.__last = cfg }
global.App = (cfg) => { pages.__app = cfg }
global.getApp = () => ({ globalData: {}, ensureLogin: () => true })

function load(file) {
  const abs = path.join(MP, file)
  delete require.cache[require.resolve(abs)]
  require(abs)
  const cfg = pages.__last
  delete pages.__last
  const inst = Object.create(null)
  Object.assign(inst, cfg)
  inst.data = JSON.parse(JSON.stringify(cfg.data || {}))
  inst.setData = function (patch) { Object.assign(this.data, patch || {}) }
  return inst
}

const wait = (ms) => new Promise((r) => setTimeout(r, ms))
let failed = 0
function check(name, cond, detail) {
  if (cond) { console.log('  ✔', name) }
  else { failed++; console.log('  ✘', name, detail === undefined ? '' : JSON.stringify(detail).slice(0, 300)) }
}

(async () => {
  const store = require(path.join(MP, 'utils/api.js'))

  console.log('\n[1] 登录（与小程序同一套接口）')
  const ses = await store.api.login(ACCOUNT, PASSWORD)
  // 登录页做的就是这三步：存令牌、存部门、存会话快照
  store.saveToken(ses.token)
  store.saveDept(ses.defaultDeptId || (ses.departments || [{}])[0].id)
  store.saveSession({ team: ses.team, user: ses.user, plan: ses.plan })
  check('拿到令牌', !!store.token())
  check('有默认部门', !!store.deptId(), store.deptId())
  check('团队名', !!ses.team || !!ses.user, ses.team)

  console.log('\n[2] 首页 onShow：数据能喂给 wxml')
  const index = load('pages/index/index.js')
  index.onShow()
  await wait(3500)
  check('没有错误提示', !index.data.error, index.data.error)
  check('loading 已结束', index.data.loading === false)
  check('线索非空', Array.isArray(index.data.leads) && index.data.leads.length > 0, index.data.leads.length)
  const l0 = (index.data.leads || [])[0] || {}
  check('线索有标题', !!l0.title, l0.title)
  check('线索有金额文案字段', 'amount' in l0)
  check('线索有下次节点文案', !!l0.next, l0.next)
  check('线索有状态中文', !!l0.stateText, l0.stateText)
  check('待办是数组', Array.isArray(index.data.todos))
  for (const t of index.data.todos || []) {
    check(`待办「${t.label}」有 tag`, !!t.tag, t)
    if (t.kind === 'milestone') check(`待办「${t.label}」带 projectId`, !!t.id && t.id !== 'undefined', t.id)
  }

  console.log('\n[3] 点第一条线索：openLead 跳转正确')
  index.openLead({ currentTarget: { dataset: { id: l0.id } } })
  const nav = events.filter((e) => e[0] === 'navigateTo').pop()
  check('跳到详情页并带 id', !!nav && nav[1] === '/pages/lead/lead?id=' + l0.id, nav)
  index.openLead({ currentTarget: { dataset: { id: 'undefined' } } })
  check('id 为 undefined 时不跳转、给提示', events.filter((e) => e[0] === 'toast').length > 0)

  console.log('\n[4] 详情页 onLoad：字段与节点/进展都能显示')
  const lead = load('pages/lead/lead.js')
  lead.onLoad({ id: l0.id })
  await wait(3000)
  check('没有错误', !lead.data.error, lead.data.error)
  check('标题', !!lead.data.p.title, lead.data.p.title)
  check('状态中文', !!lead.data.p.stateText, lead.data.p.stateText)
  check('节点数组', Array.isArray(lead.data.milestones))
  for (const m of lead.data.milestones || []) {
    check(`节点「${m.label}」有时间或待定`, !!m.when, m)
    check(`节点「${m.label}」类型是中文`, !/^[a-z_]+$/.test(m.label), m.label)
  }
  check('进展数组', Array.isArray(lead.data.activities))
  for (const a of lead.data.activities || []) {
    check('进展有正文', !!a.body)
    check('进展有时间文案', !!a.when, a.when)
  }

  console.log('\n[5] 详情页 onShow 回刷（从记进展回来能看新数据）')
  const before = JSON.stringify(lead.data.activities)
  lead.onShow()
  await wait(2500)
  check('onShow 后会重新加载（loaded 标志生效）', lead.data.loading === false)

  console.log('\n[6] 存线索页：带 projectId 进来能取到项目')
  const cap = load('pages/capture/capture.js')
  if (typeof cap.onLoad === 'function') {
    cap.onLoad({ projectId: l0.id })
    await wait(2500)
    check('没有错误', !cap.data.error, cap.data.error)
    check('自动切到「进展」模式', cap.data.mode === 'progress', cap.data.mode)
    check('顶部显示在给哪条线索记', !!cap.data.projectTitle, cap.data.projectTitle)
  } else {
    check('capture 有 onLoad', false)
  }

  console.log('\n[7] 未登录时首页应跳登录页')
  mem['radar_token'] = ''
  for (const k of Object.keys(mem)) if (/token/i.test(k)) mem[k] = ''
  const before2 = events.length
  const idx2 = load('pages/index/index.js')
  idx2.onShow()
  await wait(600)
  const relaunch = events.slice(before2).filter((e) => e[0] === 'reLaunch')
  check('跳到登录页', relaunch.length > 0, events.slice(before2))

  console.log('\n结果：' + (failed ? failed + ' 项不通过' : '全部通过'))
  process.exit(failed ? 1 : 0)
})().catch((e) => { console.error('脚本异常：', e); process.exit(2) })
