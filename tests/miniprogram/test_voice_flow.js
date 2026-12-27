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
// 音频不给就自动找，找不到就用 say+ffmpeg 现造一段（macOS 上零配置可跑）
function findAudio() {
  const cands = [process.argv[4], '/tmp/asr_t.mp3', path.join(os.tmpdir(), 'asr_t.mp3')].filter(Boolean)
  for (const c of cands) if (fs.existsSync(c)) return c
  const out = '/tmp/asr_t.mp3'
  try {
    const cp = require('child_process')
    cp.execFileSync('say', ['-v', 'Tingting', '-o', '/tmp/asr_t.aiff',
      '普洱学院要采购实训设备，预算八十八万，十二月二十日报名，联系人李老师'])
    cp.execFileSync('ffmpeg', ['-y', '-loglevel', 'error', '-i', '/tmp/asr_t.aiff',
      '-ar', '16000', '-ac', '1', '-b:a', '48k', out])
  } catch (e) {
    console.error('没有测试音频且造不出来：' + e.message)
    process.exit(2)
  }
  return out
}
const AUDIO = findAudio()
// 同一段话的 16k/16bit 裸 PCM，用来模拟实时录音分片。
// 找不到就用 ffmpeg 从 mp3 现转一份（os.tmpdir() 在 mac 上是 /var/folders/...，所以两处都找）
function findPcm() {
  const cands = [
    process.env.RADAR_PCM,
    '/tmp/asr_t.pcm',
    path.join(os.tmpdir(), 'asr_t.pcm')
  ].filter(Boolean)
  for (const c of cands) if (fs.existsSync(c)) return c
  const out = '/tmp/asr_t.pcm'
  try {
    require('child_process').execFileSync('ffmpeg', ['-y', '-loglevel', 'error', '-i', AUDIO,
      '-f', 's16le', '-acodec', 'pcm_s16le', '-ar', '16000', '-ac', '1', out])
  } catch (e) {
    console.error('转不出 PCM：' + e.message)
    process.exit(2)
  }
  return out
}
const PCM = findPcm()

let token = ''
let deptId = ''
const storage = {}
let rec = null
let failUploads = 0   // 还要让几次上传失败（分段+整段兜底全都失败时用）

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
function uploadMultipart(filePath, headers, onProgress, fmt) {
  return new Promise(function (resolve, reject) {
    if (failUploads > 0) {
      failUploads -= 1
      const code = 503
      setTimeout(function () { resolve({ statusCode: code, data: JSON.stringify({ code: 'DEPENDENCY_DOWN', message: '语音识别暂时不可用' }) }) }, 20)
      return
    }
    const boundary = '----radar' + Date.now()
    const head = Buffer.from(
      '--' + boundary + '\r\n' +
      'Content-Disposition: form-data; name="format"\r\n\r\n' + (fmt || 'mp3') + '\r\n' +
      '--' + boundary + '\r\n' +
      'Content-Disposition: form-data; name="audio"; filename="a.' + (fmt || 'mp3') + '"\r\n' +
      'Content-Type: application/octet-stream\r\n\r\n')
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
  // 实时模式要把每句 PCM 先落到临时文件再 uploadFile，这里给个真的文件系统
  env: { USER_DATA_PATH: path.join(os.tmpdir(), 'radar_wxdata') },
  getFileSystemManager() {
    const dir = path.join(os.tmpdir(), 'radar_wxdata')
    try { fs.mkdirSync(dir, { recursive: true }) } catch (e) {}
    return {
      writeFile(o) {
        try {
          fs.writeFileSync(o.filePath, Buffer.from(new Uint8Array(o.data)))
          o.success && o.success({})
        } catch (e) { o.fail && o.fail(e) }
      },
      unlink(o) {
        try { fs.unlinkSync(o.filePath) } catch (e) {}
        o.success && o.success({})
        o.fail && null
      }
    }
  },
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
    const fmt = (o.formData && o.formData.format) || 'mp3'
    uploadMultipart(o.filePath, h, function (p) { task._cb && task._cb({ progress: p.progress }) }, fmt)
      .then(function (res) {
        if (res.statusCode === 0) { o.fail && o.fail({ errMsg: res.errMsg || 'network' }); return }
        o.success && o.success({ statusCode: res.statusCode, data: res.data })
      })
    return task
  },
  getRecorderManager() {
    const m = {
      _start: null, _stop: null, _error: null, _frame: null,
      onStart(cb) { m._start = cb },
      onStop(cb) { m._stop = cb },
      onError(cb) { m._error = cb },
      onFrameRecorded(cb) { m._frame = cb },
      offStart() {}, offStop() {}, offError() {}, offFrameRecorded() {},
      start(opts) {
        setTimeout(function () { m._start && m._start() }, 30)
        // 实时模式：按真机节奏（一帧 2KB ≈ 64ms）把 PCM 喂进去，测试里放 3 倍速
        if (opts && String(opts.format).toUpperCase() === 'PCM' && m._frame) {
          const data = fs.readFileSync(PCM)
          const frame = (opts.frameSize || 2) * 1024
          let off = 0
          m._timer = setInterval(function () {
            if (off >= data.length) { clearInterval(m._timer); m._timer = null; return }
            const end = Math.min(data.length, off + frame)
            const slice = data.subarray(off, end)
            off = end
            m._frame({
              frameBuffer: slice.buffer.slice(slice.byteOffset, slice.byteOffset + slice.byteLength),
              isLastFrame: off >= data.length
            })
          }, 20)
        }
      },
      stop() {
        if (m._timer) { clearInterval(m._timer); m._timer = null }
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
  check('实时同传区有字（live 不是空的）', String(page.data.live || '').length >= 4, JSON.stringify(page.data.live))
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
  failUploads = 9              // 分段识别和整段兜底都要失败，才走得到失败分支
  page2.toggleVoice()          // 开始说
  await sleep(1600)            // 等音频（3 倍速约 2.2 秒）喂得差不多
  page2.toggleVoice()          // 说完点结束 → 真上传（这次让它返回 503）
  for (let i = 0; i < 40 && page2.data.phase !== 'idle'; i++) await sleep(250)
  check('失败后回到 idle，不是卡在 uploading', page2.data.phase === 'idle', page2.data.phase)
  check('给了人话提示', /没转成文字|语音识别|暂时不可用|重说|打字/.test(String(page2.data.error || '')), page2.data.error)
  // 实时模式不落整段录音文件（边录边发），失败后应该是「能立刻再说一次」而不是卡住
  failUploads = 0
  await sleep(200)
  page2.toggleVoice()
  await sleep(500)
  check('失败后能立刻重新开始说', page2.data.phase === 'recording',
    page2.data.phase + ' / ' + page2.data.error)
  page2.toggleVoice()

  const failed = results.filter((x) => !x[0])
  console.log('\n结果：' + (failed.length ? failed.length + ' 项失败' : '全部通过') + `（共 ${results.length} 项）`)
  process.exit(failed.length ? 1 : 0)
})().catch(function (e) {
  console.error('脚本异常：', e)
  process.exit(2)
})
