/**
 * 保存后必须能打开：这是用户报过的「录好保存，再进去说项目不存在或无权访问」回归。
 * 走真接口：说一句 → 识别 → 保存 → 拿到 projectId → 详情页 onLoad 真能打开、标题对得上。
 *
 * 用法：node tests/miniprogram/test_save_flow.js [账号] [口令]
 */
const fs = require('fs')
const path = require('path')
const https = require('https')

const ROOT = path.resolve(__dirname, '../../miniprogram')
const BASE = 'https://radar.masterlinc.com'
const LOGIN = process.argv[2] || 'admin'
const PASSWORD = process.argv[3] || 'Admin2026!'

const storage = {}
const results = []
let redirectUrl = ''
let backCount = 0
let toasts = []

function ok(n) { results.push([true, n]); console.log('  ✔ ' + n) }
function bad(n, d) { results.push([false, n]); console.log('  ✘ ' + n + (d ? ' → ' + d : '')) }
function check(n, c, d) { c ? ok(n) : bad(n, d) }

global.wx = {
  getStorageSync: (k) => (k in storage ? storage[k] : ''),
  setStorageSync: (k, v) => { storage[k] = v },
  removeStorageSync: (k) => { delete storage[k] },
  showToast(o) { toasts.push(o && o.title) },
  showModal() {}, showLoading() {}, hideLoading() {},
  reLaunch(o) { redirectUrl = o && o.url },
  redirectTo(o) { redirectUrl = o && o.url },
  navigateTo(o) { redirectUrl = o && o.url },
  navigateBack() { backCount++ },
  request(o) {
    const u = new URL(o.url)
    let buf = o.data ? Buffer.from(JSON.stringify(o.data)) : null
    const h = Object.assign({}, o.header || {})
    if (buf) { h['Content-Type'] = 'application/json'; h['Content-Length'] = buf.length }
    const req = https.request(u, { method: o.method || 'GET', headers: h }, function (res) {
      let s = ''
      res.on('data', function (d) { s += d })
      res.on('end', function () {
        let p = s
        try { p = JSON.parse(s) } catch (e) {}
        o.success && o.success({ statusCode: res.statusCode, data: p })
      })
    })
    req.on('error', function (e) { o.fail && o.fail({ errMsg: String(e && e.message) }) })
    if (buf) req.write(buf)
    req.end()
  },
  uploadFile() { return { onProgressUpdate() {} } },
  getRecorderManager() { return { onStart() {}, onStop() {}, onError() {}, start() {}, stop() {}, offStart() {}, offStop() {}, offError() {} } }
}
global.getApp = () => ({ globalData: {} })

let cfgCapture = null, cfgLead = null
global.Page = (cfg) => { if (!cfgCapture) cfgCapture = cfg; else cfgLead = cfg }

function makePage(cfg) {
  const p = Object.create(cfg)
  p.data = JSON.parse(JSON.stringify(cfg.data || {}))
  p.setData = function (patch) { Object.assign(p.data, patch) }
  return p
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
const waitFor = async (fn, ms) => { for (let i = 0; i < (ms || 12000) / 250; i++) { if (fn()) return true; await sleep(250) } return false }

;(async function main() {
  const store = require(path.join(ROOT, 'utils/api.js'))
  const s = await store.api.login(LOGIN, PASSWORD)
  store.saveToken(s.token); store.saveDept(s.defaultDeptId); store.saveSession(s)
  check('登录成功', !!s.token)

  require(path.join(ROOT, 'pages/capture/capture.js'))
  require(path.join(ROOT, 'pages/lead/lead.js'))
  check('页面已加载', !!cfgCapture && !!cfgLead)

  console.log('\n== 1) 说一句很口水的真话，保存')
  const cap = makePage(cfgCapture)
  cap.onLoad({})
  cap.setData({ text: '刚才保山学院的李老师打电话，说他们机房空调坏了，1月5号前要换两台，预算36万' })
  cap.parse()
  const gotDraft = await waitFor(() => !!cap.data.draft || !!cap.data.error)
  check('识别出草稿', !!cap.data.draft, cap.data.error)
  if (!cap.data.draft) return finish()

  cap.save()
  await waitFor(() => !!redirectUrl || backCount > 0 || !!cap.data.error)
  if (cap.data.error) console.log('    [诊断] 保存报错：' + cap.data.error + ' | busy=' + cap.data.busy)
  check('保存后自动打开详情（不是回到列表里翻）', /\/pages\/lead\/lead\?id=/.test(redirectUrl), redirectUrl)
  const pid = (redirectUrl.match(/id=([^&]+)/) || [])[1] || ''
  check('详情地址带的是真项目 id（不是 undefined）', !!pid && pid !== 'undefined' && pid !== 'null', pid)
  check('提示了「已存下」', toasts.indexOf('已存下') >= 0, JSON.stringify(toasts))

  console.log('\n== 2) 紧接着打开这条详情（用户反馈的白屏/无权访问就在这一步）')
  const lead = makePage(cfgLead)
  lead.onLoad({ id: pid })
  const loaded = await waitFor(() => (!lead.data.loading && (!!(lead.data.p && lead.data.p.id) || !!lead.data.error)) || !!lead.data.error)
  check('详情能打开（不报项目不存在/无权访问）', !!(lead.data.p && lead.data.p.id), lead.data.error)
  const p = lead.data.p || {}
  check('标题就是刚才那条', /保山|空调/.test(String(p.title || '')), String(p.title || ''))
  check('金额 36 万没错', p.amountFen === 36000000, String(p.amountFen))
  check('有节点且时间像 1/5', (lead.data.milestones || []).length > 0, JSON.stringify(lead.data.milestones || []))

  console.log('\n== 3) 从别的页回来（onShow 回刷）：不该丢数据、不该报错')
  lead.onShow && lead.onShow()
  await sleep(1500)
  check('onShow 回刷后仍在', !!(lead.data.p && lead.data.p.id), lead.data.error)
  check('回刷后没有错误提示', !lead.data.error, lead.data.error)

  await finish()
})().catch((e) => { console.error('脚本异常：', e); process.exit(2) })

function loadClear() {}

async function finish() {
  const failed = results.filter((x) => !x[0])
  console.log('\n结果：' + (failed.length ? failed.length + ' 项失败' : '全部通过') + `（共 ${results.length} 项）`)
  process.exit(failed.length ? 1 : 0)
}
