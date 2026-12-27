/**
 * 实时语音（类飞书「边说边出字」）专项联调。真打线上接口，不 mock 识别结果。
 *
 * 验的就是用户提的两件事：
 *   1) 说话过程中字就要一句一句冒出来，不能等松手才动
 *   2) 声纹一定要跟着真实音量动，静音要看得出来（用户报过"录音没上去"）
 * 外加两条工程约束：识别调用次数要可控（免费额度 5000 次/月）、声音小的时候要有兜底。
 *
 * 用法：node tests/miniprogram/test_realtime_voice.js [账号] [口令]
 * 依赖：/tmp/asr_seg3.pcm（三段话中间各夹 1 秒静音）、/tmp/asr_quiet.pcm（同内容 22% 音量）
 */
const fs = require('fs')
const path = require('path')
const https = require('https')
const os = require('os')

const ROOT = path.resolve(__dirname, '../../miniprogram')
const BASE = 'https://radar.masterlinc.com'
const LOGIN = process.argv[2] || 'admin'
const PASSWORD = process.argv[3] || 'Admin2026!'

const PCM_LOUD = process.env.RADAR_PCM_SEG || '/tmp/asr_seg3.pcm'
const PCM_QUIET = process.env.RADAR_PCM_QUIET || '/tmp/asr_quiet.pcm'

const storage = {}
let pcmPath = PCM_LOUD
let frameSpeed = 20            // 每 20ms 喂一帧（真机 64ms，这里 3 倍速）
const results = []
let uploads = 0
let writeFiles = 0

function ok(n) { results.push([true, n]); console.log('  ✔ ' + n) }
function bad(n, d) { results.push([false, n]); console.log('  ✘ ' + n + (d ? ' → ' + d : '')) }
function check(n, c, d) { c ? ok(n) : bad(n, d) }

function uploadMultipart(filePath, headers, onProgress, fmt) {
  return new Promise(function (resolve) {
    uploads += 1
    const boundary = '----rt' + Date.now()
    const head = Buffer.from(
      '--' + boundary + '\r\n' +
      'Content-Disposition: form-data; name="format"\r\n\r\n' + (fmt || 'pcm') + '\r\n' +
      '--' + boundary + '\r\n' +
      'Content-Disposition: form-data; name="audio"; filename="s.' + (fmt || 'pcm') + '"\r\n' +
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
      res.on('end', function () {
        if (process.env.RADAR_DEBUG) console.log('    [upload] ' + (fmt || 'pcm') + ' ' + file.length + 'B → ' + res.statusCode + ' ' + String(buf).slice(0, 120))
        resolve({ statusCode: res.statusCode, data: buf, bytes: body.length })
      })
    })
    req.on('error', function (e) { resolve({ statusCode: 0, data: '', errMsg: String(e && e.message) }) })
    req.write(body)
    req.end()
  })
}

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
    const fmt = (o.formData && o.formData.format) || 'pcm'
    uploadMultipart(o.filePath, h, null, fmt).then(function (res) {
      if (res.statusCode === 0) { o.fail && o.fail({ errMsg: res.errMsg || 'network' }); return }
      o.success && o.success({ statusCode: res.statusCode, data: res.data })
    })
    return task
  },
  env: { USER_DATA_PATH: path.join(os.tmpdir(), 'radar_wxdata') },
  getFileSystemManager() {
    const dir = path.join(os.tmpdir(), 'radar_wxdata')
    try { fs.mkdirSync(dir, { recursive: true }) } catch (e) {}
    return {
      writeFile(o) {
        writeFiles += 1
        try {
          fs.writeFileSync(o.filePath, Buffer.from(new Uint8Array(o.data)))
          o.success && o.success({})
        } catch (e) { o.fail && o.fail(e) }
      },
      unlink(o) { try { fs.unlinkSync(o.filePath) } catch (e) {} o.success && o.success({}) }
    }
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
        setTimeout(function () { m._start && m._start() }, 20)
        if (opts && String(opts.format).toUpperCase() === 'PCM' && m._frame) {
          const data = fs.readFileSync(pcmPath)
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
          }, frameSpeed)
        }
      },
      stop() {
        if (m._timer) { clearInterval(m._timer); m._timer = null }
        setTimeout(function () { m._stop && m._stop({ tempFilePath: '', duration: 9000 }) }, 20)
      }
    }
    return m
  }
}
global.getApp = () => ({ globalData: {} })

let pageConfig = null
global.Page = (cfg) => { pageConfig = cfg }
function makePage(cfg) {
  const page = Object.create(cfg)
  page.data = JSON.parse(JSON.stringify(cfg.data || {}))
  page.setData = function (patch) { Object.assign(page.data, patch) }
  return page
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
/** 等条件成立，返回耗时毫秒；超时返回 -1。网络往返有冷启动，不能靠固定 sleep 猜。 */
async function waitFor(fn, ms) {
  const t0 = Date.now()
  while (Date.now() - t0 < ms) {
    if (fn()) return Date.now() - t0
    await sleep(60)
  }
  return -1
}

;(async function main() {
  for (const f of [PCM_LOUD, PCM_QUIET]) {
    if (!fs.existsSync(f)) {
      console.error('缺少测试音频：' + f)
      process.exit(2)
    }
  }
  const store = require(path.join(ROOT, 'utils/api.js'))
  const r = await store.api.login(LOGIN, PASSWORD)
  check('登录成功', !!r.token)
  store.saveToken(r.token)
  store.saveDept(r.defaultDeptId || (r.departments && r.departments[0] && r.departments[0].id))
  store.saveSession(r)
  require(path.join(ROOT, 'pages/capture/capture.js'))
  check('capture 页注册', !!pageConfig)

  console.log('\n== A) 边说边出字：不用等松手，录音中就该冒字')
  const page = makePage(pageConfig)
  page.onLoad({})
  uploads = 0; writeFiles = 0
  page.toggleVoice()
  await sleep(150)
  check('进入录音态', page.data.phase === 'recording', page.data.phase)

  // 全程采样声纹（真机上是音量驱动的，说话时应该有高柱子）
  let maxBar = 0
  const samp = setInterval(function () {
    const lv = page.data.levels || []
    for (const v of lv) if (v > maxBar) maxBar = v
  }, 25)

  // 关键断言：录音还在进行时（还没松手）就应该有字冒出来
  const dtFirst = await waitFor(() => String(page.data.live || '').length >= 2, 6000)
  check('录音过程中就出字（不用等松手）', dtFirst > 0 && page.data.phase === 'recording',
    '耗时 ' + dtFirst + 'ms / phase=' + page.data.phase + ' / live=' + JSON.stringify(page.data.live))
  check('界面标了已出几句', page.data.segCount >= 1, String(page.data.segCount))
  check('第一句出字在 4 秒内（含断句停顿 + 上传识别）', dtFirst > 0 && dtFirst < 4000, dtFirst + 'ms')

  const dtMore = await waitFor(() => page.data.segCount >= 2, 8000)
  check('继续说会一句一句往上加', dtMore > 0, 'segCount=' + page.data.segCount + ' / live=' + JSON.stringify(page.data.live))

  clearInterval(samp)
  check('声纹跟着音量动（出现过 > 40 的高柱）', maxBar > 40, '最高 ' + maxBar)

  page.toggleVoice()
  for (let i = 0; i < 80 && page.data.phase !== 'idle'; i++) await sleep(200)
  check('松手后收尾完成回到 idle', page.data.phase === 'idle', page.data.phase)
  check('没有报错', !page.data.error, page.data.error)
  const text = String(page.data.text || '')
  check('文字落到输入框', text.length >= 6, JSON.stringify(text))
  check('听出了客户名（普洱学院）', /普洱/.test(text), JSON.stringify(text))
  check('听出了金额或时间', /八十八万|88万|预算|十二月|12月/.test(text), JSON.stringify(text))
  check('分段识别的次数在额度内（≤ 6 次）', uploads <= 6, uploads + ' 次')
  check('临时 PCM 文件写完就删（写入次数 ≥ 上传次数）', writeFiles >= uploads, writeFiles + '/' + uploads)

  for (let i = 0; i < 40 && !page.data.draft; i++) await sleep(200)
  check('自动出了 AI 识别草稿', !!page.data.draft, page.data.error)

  console.log('\n== B) 声音很小：门限判不出话，也要靠整段兜底出字')
  pcmPath = PCM_QUIET
  const q = makePage(pageConfig)
  q.onLoad({})
  uploads = 0
  q.toggleVoice()
  await sleep(3400)                 // 整段喂完
  const segByVad = q.data.segCount
  q.toggleVoice()
  for (let i = 0; i < 80 && q.data.phase !== 'idle'; i++) await sleep(200)
  check('轻声也最终回到 idle', q.data.phase === 'idle', q.data.phase)
  check('轻声也出了字（整段兜底生效）', String(q.data.text || '').length >= 4, JSON.stringify(q.data.text))
  check('轻声只花了很少的调用（≤ 3 次，不是把整段切碎乱发）', uploads <= 3,
    uploads + ' 次 / VAD 切出 ' + segByVad + ' 句')

  console.log('\n== C) 一直说不带停顿：长句也得按时切，不能憋到 60 秒')
  pcmPath = PCM_LOUD
  const c = makePage(pageConfig)
  c.onLoad({})
  let segSizes = []
  const origTp = store.api.transcribePcm
  store.api.transcribePcm = function (buf) {
    segSizes.push(buf.byteLength)
    return origTp.apply(store.api, [buf])
  }
  c.toggleVoice()
  await sleep(300)
  // 灌 11 秒连续有声（不插静音），模拟用户一口气说不停
  const tone = Buffer.alloc(32 * 11000)
  for (let i = 0; i < tone.length; i += 2) tone.writeInt16LE((((i / 2) % 40) - 20) * 500, i)
  for (let off = 0; off < tone.length; off += 2048) {
    const slice = tone.subarray(off, Math.min(tone.length, off + 2048))
    c.onFrame(slice.buffer.slice(slice.byteOffset, slice.byteOffset + slice.byteLength))
  }
  await waitFor(() => segSizes.length >= 2, 8000)
  store.api.transcribePcm = origTp
  check('一口气说不停也会按 5 秒切开上屏', segSizes.length >= 2, segSizes.length + ' 段')
  const maxSeg = Math.max.apply(null, segSizes.concat([0]))
  check('每段不超过 5.2 秒（上传不会过大）', maxSeg <= 32 * 5200 + 4096, maxSeg + 'B ≈ ' + Math.round(maxSeg / 32) + 'ms')
  c.toggleVoice()
  await sleep(300)

  const failed = results.filter((x) => !x[0])
  console.log('\n结果：' + (failed.length ? failed.length + ' 项失败' : '全部通过') + `（共 ${results.length} 项）`)
  process.exit(failed.length ? 1 : 0)
})().catch(function (e) {
  console.error('脚本异常：', e)
  process.exit(2)
})
