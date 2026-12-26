/**
 * 语音录入全链路联调（不是 mock 假成功，真打线上接口）：
 *   按住说话 → 麦克风启动 → 声纹/计时 → 停止 → 真上传音频 → 腾讯云一句话识别
 *   → 文本回填到输入框 → 自动 AI 识别出草稿
 * 再验失败分支：上传失败要留录音可重传、文案要说人话。
 *
 * 用法：node tests/miniprogram/test_voice_flow.js [账号] [口令] [音频路径]
 */
const fs = require('fs')
const path = require('path')
const https = require('https')
const os = require('os')

const ROOT = path.resolve(__dirname, '../../miniprogram')
const BASE = 'https://radar.masterlinc.com'
const LOGIN = process.argv[2] || 'admin'
const PASSWORD = process.argv[3] || 'Admin2026!'
const AUDIO = process.argv[4] || path.join(os.tmpdir(), 'asr_t.mp3')

let token = ''
let deptId = ''
const storage = {}
let rec = null
let failNextUpload = null

const results = []
function ok(name) { results.push([true, name]); console.log('  ✔ ' + name) }
function bad(name, detail) { results.push([false, name]); console.log('  ✘ ' + name + (detail ? ' → ' + detail : '')) }
function check(name, cond, detail) { cond ? ok(name) : bad(name, detail) }

function postJson(pathname, body, headers) {
  return new Promise(function (resolve, reject) {
    const data = Buffer.from(JSON.stringify(body || {}))
    const req = https.request(BASE + pathname, {
      method: 'POST',
      headers: Object.assign({ 'Content-Type': 'application/json', 'Content-Length': data.length }, headers || {})
    }, function (res) {
      let buf = ''
      res.on('data', function (d) { buf += d })
      res.on('end', function () {
        let json = {}
        try { json = JSON.parse(buf) } catch (e) {}
        resolve({ statusCode: res.statusCode, body: json })
      })
    })
    req.on('error', reject)
    req.write(data)
    req.end()
  })
}

/** 真 multipart 上传，模拟 wx.uploadFile 的成功/失败两种形态。 */
function uploadMultipart(filePath, headers, onProgress) {
  return new Promise(function (resolve, reject) {
    if (failNextUpload) {
      const code = failNextUpload
      failNextUpload = null
      setTimeout(function () { resolve({ statusCode: code, data: JSON.stringify({ code: 'DEPENDENCY_DOWN', message: '语音识别暂时不可用' }) }) }, 20)
      return
    }
    const boundary = '----radar' + Date.now()
    const head = Buffer.from(
      '--' + boundary + '\r\n' +
      'Content-Disposition: form-data; name="format"\r\n\r\nmp3\r\n' +
      '--' + boundary + '\r\n' +
      'Content-Disposition: form-data; name="audio"; filename="a.mp3"\r\n' +
      'Content-Type: audio/mpeg\r\n\r\n')
    const tail = Buffer.from('\r\n--' + boundary + '--\r\n')
    const file = fs.readFileSync(filePath)
    const body = Buffer.concat([head, file, tail])
    const req = https.request(BASE + '/api/v1/transcriptions', {
      method: 'POST',
      headers: Object.assign({
        'Content-Type': 'multipart/form-data; boundary=' + boundary,
        'Content-Length': body.length
      }, headers)
    }, function (res) {
      let buf = ''
      res.on('data', function (d) { buf += d })
      res.on('end', function () { resolve({ statusCode: res.statusCode, data: buf }) })
    })
    req.on('error', function (e) { resolve({ statusCode: 0, data: '', errMsg: String(e && e.message) }) })
    let sent = 0
    const chunk = Math.ceil(body.length / 4)
    const timer = setInterval(function () {
      sent = Math.min(body.length, sent + chunk)
      if (onProgress) onProgress({ progress: Math.round(sent / body.length * 100) })
      if (sent >= body.length) clearInterval(timer)
    }, 15)
    req.write(body)
    req.end()
  })
}

/* ---------------- mock 小程序运行时 ---------------- */
global.wx = {
  getStorageSync: (k) => (k in storage ? storage[k] : ''),
  setStorageSync: (k, v) => { storage[k] = v },
  removeStorageSync: (k) => { delete storage[k] },
  showToast() {}, showLoading() {}, hideLoading() {},
  showModal(o) { o && o.success && o.success({ confirm: true }) },
  getSetting(o) { o.success({ authSetting: { 'scope.record': true } }) },
  authorize(o) { o.success && o.success() },
  openSetting(o) { o.complete && o.complete() },
  reLaunch() {},
  request(o) {
    const u = new URL(o.url)
    let buf = o.data ? Buffer.from(JSON.stringify(o.data)) : null
    const h = Object.assign({}, o.header || {})
    if (buf) { h['Content-Type'] = 'application/json'; h['Content-Length'] = buf.length }
    const req = https.request(u, { method: o.method || 'GET', headers: h }, function (res) {
      let s = ''
      res.on('data', function (d) { s += d })
      res.on('end', function () {
        // 真机 wx.request 会按 content-type 直接把 JSON 解析成对象，mock 要还原这个行为
        let parsed = s
        try { parsed = JSON.parse(s) } catch (e) {}
        o.success && o.success({ statusCode: res.statusCode, data: parsed })
      })
    })
    req.on('error', function (e) { o.fail && o.fail({ errMsg: String(e && e.message) }) })
    if (buf) req.write(buf)
    req.end()
  },
  uploadFile(o) {
    const h = Object.assign({}, o.header || {})
    const task = { onProgressUpdate(cb) { task._cb = cb } }
    uploadMultipart(o.filePath, h, function (p) { task._cb && task._cb({ progress: p.progress }) })
      .then(function (res) {
        if (res.statusCode === 0) { o.fail && o.fail({ errMsg: res.errMsg || 'network' }); return }
        o.success && o.success({ statusCode: res.statusCode, data: res.data })
      })
    return task
  },
  getRecorderManager() {
    const m = {
      _start: null, _stop: null, _error: null,
      onStart(cb) { m._start = cb },
      onStop(cb) { m._stop = cb },
      onError(cb) { m._error = cb },
      offStart() {}, offStop() {}, offError() {},
      start() { setTimeout(function () { m._start && m._start() }, 30) },
      stop() {
        setTimeout(function () {
          m._stop && m._stop({ tempFilePath: AUDIO, duration: 3200 })
        }, 30)
      }
    }
    rec = m
    return m
  }
}
global.getApp = () => ({ globalData: {} })

let pageConfig = null
global.Page = (cfg) => { pageConfig = cfg }

/* ---------------- 驱动页面 ---------------- */
function makePage(cfg) {
  const page = Object.create(cfg)
  page.data = JSON.parse(JSON.stringify(cfg.data || {}))
  page.setData = function (patch) { Object.assign(page.data, patch) }
  return page
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

;(async function main() {
  if (!fs.existsSync(AUDIO)) {
    console.error('缺少测试音频：' + AUDIO + '\n先用 say -v Tingting -o /tmp/asr_t.aiff "…" && ffmpeg -i /tmp/asr_t.aiff -ar 16000 -ac 1 /tmp/asr_t.mp3')
    process.exit(2)
  }

  console.log('== 0) 登录并落盘令牌（同小程序登录页的三步）')
  const store = require(path.join(ROOT, 'utils/api.js'))
  const r = await store.api.login(LOGIN, PASSWORD)
  check('登录成功', !!r.token, JSON.stringify(r).slice(0, 120))
  token = r.token
  deptId = r.defaultDeptId || (r.departments && r.departments[0] && r.departments[0].id)
  store.saveToken(token); store.saveDept(deptId); store.saveSession(r)

  require(path.join(ROOT, 'pages/capture/capture.js'))
  check('capture 页注册', !!pageConfig)

  const page = makePage(pageConfig)
  page.onLoad({})

  console.log('\n== 1) 点一下红圈开始说话：声纹、计时、录音态都要出现')
  page.toggleVoice()
  await sleep(200)
  check('phase=recording（界面显示正在录音）', page.data.phase === 'recording', page.data.phase)
  check('recording=true（红圈变结束）', page.data.recording === true)
  check('声纹柱已生成 24 根', (page.data.bars || []).length === 24, String((page.data.bars || []).length))
  await sleep(1200)
  check('计时器在走（recordSec ≥ 1）', page.data.recordSec >= 1, String(page.data.recordSec))

  console.log('\n== 2) 再点一下结束：真上传 + 真识别 + 文本回填')
  page.toggleVoice()
  for (let i = 0; i < 60 && page.data.phase !== 'idle'; i++) await sleep(250)
  check('上传结束回到 idle', page.data.phase === 'idle', page.data.phase)
  check('进度到 100%', page.data.progress === 100, String(page.data.progress))
  const text = String(page.data.text || '')
  check('识别文本已回填到输入框', text.length >= 4, JSON.stringify(text))
  check('识别内容像话（含地点或预算）', /普洱|预算|空调|李老师/.test(text), JSON.stringify(text))
  check('没有报错提示', !page.data.error, page.data.error)

  console.log('\n== 3) 转写完自动跑 AI 识别，出草稿')
  for (let i = 0; i < 40 && !page.data.draft; i++) await sleep(250)
  check('自动出了识别草稿', !!page.data.draft, page.data.error)
  const f = (page.data.draft && page.data.draft.fields) || {}
  check('草稿有标题', !!f.title, JSON.stringify(f).slice(0, 120))
  check('草稿认得客户', !!f.accountName, JSON.stringify(f.accountName))
  // 界面上的节点是页面自己翻译过的一份（kind 已经是中文），不是原始 fields
  const ms = page.data.milestones || []
  check('草稿有节点', ms.length > 0, JSON.stringify(ms).slice(0, 160))
  check('节点类型显示成中文（不露英文 kind）',
    ms.length > 0 && ms.every((m) => !/^[a-z_]+$/.test(String(m.kind))), JSON.stringify(ms).slice(0, 160))
  check('节点有时间', ms.length > 0 && ms.every((m) => !!m.when), JSON.stringify(ms).slice(0, 160))

  console.log('\n== 4) 上传失败：要留录音、说人话、能一键重传')
  const page2 = makePage(pageConfig)
  page2.onLoad({})
  failNextUpload = 503
  page2.toggleVoice()          // 开始说
  await sleep(200)
  page2.toggleVoice()          // 说完点结束 → 真上传（这次让它返回 503）
  for (let i = 0; i < 40 && page2.data.phase !== 'idle'; i++) await sleep(250)
  check('失败后回到 idle，不是卡在 uploading', page2.data.phase === 'idle', page2.data.phase)
  check('给了人话提示', /没转成文字|语音识别|暂时不可用|重说|打字/.test(String(page2.data.error || '')), page2.data.error)
  check('录音留着可重传', !!page2.data.lastRec, JSON.stringify(page2.data.lastRec))
  page2.retryUpload()
  for (let i = 0; i < 60 && page2.data.phase !== 'idle'; i++) await sleep(250)
  check('重传后拿到文字', String(page2.data.text || '').length >= 4, JSON.stringify(page2.data.text))

  const failed = results.filter((x) => !x[0])
  console.log('\n结果：' + (failed.length ? failed.length + ' 项失败' : '全部通过') + `（共 ${results.length} 项）`)
  process.exit(failed.length ? 1 : 0)
})().catch(function (e) {
  console.error('脚本异常：', e)
  process.exit(2)
})
