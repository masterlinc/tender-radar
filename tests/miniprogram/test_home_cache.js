/**
 * 首页首屏速度专项联调（真打线上接口）。
 *
 * 用户报的问题：「手机端进去很慢才会出现数据」。
 * 这里量三件事：
 *   1) 有缓存时，进页面是不是立刻就有内容（不等网络）
 *   2) 首次（无缓存）是不是先出骨架、再出数据
 *   3) 刚切回来 8 秒内不要重复发请求（省电、省冷启动）
 *
 * 用法：node tests/miniprogram/test_home_cache.js [账号] [口令]
 */
const fs = require('fs')
const path = require('path')
const https = require('https')

const ROOT = path.resolve(__dirname, '../../miniprogram')
const BASE = 'https://radar.masterlinc.com'
const LOGIN = process.argv[2] || 'admin'
const PASSWORD = process.argv[3] || 'Admin2026!'

const storage = {}
let homeCalls = 0
let homeDelayMs = 0

const results = []
function ok(n) { results.push([true, n]); console.log('  ✔ ' + n) }
function bad(n, d) { results.push([false, n]); console.log('  ✘ ' + n + (d ? ' → ' + d : '')) }
function check(n, c, d) { c ? ok(n) : bad(n, d) }

global.wx = {
  getStorageSync: (k) => (k in storage ? storage[k] : ''),
  setStorageSync: (k, v) => { storage[k] = v },
  removeStorageSync: (k) => { delete storage[k] },
  showToast() {}, showLoading() {}, hideLoading() {},
  showModal(o) { o && o.success && o.success({ confirm: true }) },
  getSetting(o) { o.success({ authSetting: {} }) },
  reLaunch() {}, stopPullDownRefresh() {},
  request(o) {
    const u = new URL(o.url)
    if (/\/wx\/home/.test(u.pathname)) homeCalls += 1
    const run = function () {
      let buf = o.data ? Buffer.from(JSON.stringify(o.data)) : null
      const h = Object.assign({}, o.header || {})
      if (buf) { h['Content-Type'] = 'application/json'; h['Content-Length'] = buf.length }
      const req = https.request(u, { method: o.method || 'GET', headers: h }, function (res) {
        let s = ''
        res.on('data', function (d) { s += d })
        res.on('end', function () {
          let parsed = s
          try { parsed = JSON.parse(s) } catch (e) {}
          o.success && o.success({ statusCode: res.statusCode, data: parsed })
        })
      })
      req.on('error', function (e) { o.fail && o.fail({ errMsg: String(e && e.message) }) })
      if (buf) req.write(buf)
      req.end()
    }
    // 需要模拟"网络慢"时把首个响应拖后，验缓存是不是真的不依赖网络
    if (homeDelayMs > 0) setTimeout(run, homeDelayMs)
    else run()
  }
}
global.getApp = () => ({ globalData: {} })

let pageConfig = null
global.Page = (cfg) => { pageConfig = cfg }
function makePage() {
  const page = Object.create(pageConfig)
  page.data = JSON.parse(JSON.stringify(pageConfig.data || {}))
  page.setData = function (patch) { Object.assign(page.data, patch) }
  return page
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
async function waitFor(fn, ms) {
  const t0 = Date.now()
  while (Date.now() - t0 < ms) {
    if (fn()) return Date.now() - t0
    await sleep(40)
  }
  return -1
}

;(async function main() {
  const store = require(path.join(ROOT, 'utils/api.js'))
  const r = await store.api.login(LOGIN, PASSWORD)
  check('登录成功', !!r.token)
  store.saveToken(r.token)
  const dept = r.defaultDeptId || (r.departments && r.departments[0] && r.departments[0].id)
  store.saveDept(dept)
  store.saveSession(r)

  require(path.join(ROOT, 'pages/index/index.js'))
  check('首页注册', !!pageConfig)

  console.log('\n== A) 第一次进（没有任何缓存）：先出骨架，再出数据')
  Object.keys(storage).forEach(function (k) { if (k.indexOf('radar_home_cache') === 0) delete storage[k] })
  const p1 = makePage()
  p1.onShow()
  check('立刻进入骨架态（不是空白）', p1.data.loading === true, String(p1.data.loading))
  const dt1 = await waitFor(() => !p1.data.loading, 12000)
  check('拿到数据后骨架消失', dt1 > 0, dt1 + 'ms')
  check('有待办或线索内容', (p1.data.todos || []).length + (p1.data.leads || []).length > 0,
    '待办 ' + (p1.data.todos || []).length + ' / 线索 ' + (p1.data.leads || []).length)
  check('不是缓存态（stale=false）', p1.data.stale === false, String(p1.data.stale))
  check('写入了缓存', Object.keys(storage).some((k) => k.indexOf('radar_home_cache') === 0),
    Object.keys(storage).join(','))
  console.log('  首次加载耗时 ' + dt1 + 'ms')

  console.log('\n== B) 第二次进（有缓存，且网络故意拖 3 秒）：必须立刻有内容')
  homeDelayMs = 3000
  const p2 = makePage()
  const t0 = Date.now()
  p2.onShow()
  const instant = Date.now() - t0
  check('onShow 同步返回就已经有内容（不等网络）',
    (p2.data.todos || []).length + (p2.data.leads || []).length > 0, '耗时 ' + instant + 'ms')
  check('onShow 不阻塞（< 200ms）', instant < 200, instant + 'ms')
  check('标成缓存态（stale=true，界面有"正在刷新"提示）', p2.data.stale === true, String(p2.data.stale))
  check('显示上次更新时间', /^\d{2}:\d{2}$/.test(String(p2.data.cacheAt)), String(p2.data.cacheAt))
  const dt3 = await waitFor(() => p2.data.stale === false, 15000)
  check('网络回来后自动转为非缓存态', dt3 > 0, dt3 + 'ms')
  homeDelayMs = 0

  console.log('\n== C) 8 秒内切回来：不重复发请求')
  const p3 = makePage()
  p3.onShow()
  await waitFor(() => !p3.data.loading && p3.data.stale === false, 12000)
  const before = homeCalls
  p3.onShow()          // 模拟从详情页切回
  p3.onShow()
  await sleep(400)
  check('切回来不重复请求（省电、少等冷启动）', homeCalls === before, '多发了 ' + (homeCalls - before) + ' 次')
  p3.onPullDownRefresh()
  await sleep(200)
  check('下拉刷新是强制的，一定重新请求', homeCalls > before, '刷新后 ' + homeCalls + ' 次')

  const failed = results.filter((x) => !x[0])
  console.log('\n结果：' + (failed.length ? failed.length + ' 项失败' : '全部通过') + `（共 ${results.length} 项）`)
  process.exit(failed.length ? 1 : 0)
})().catch(function (e) {
  console.error('脚本异常：', e)
  process.exit(2)
})
