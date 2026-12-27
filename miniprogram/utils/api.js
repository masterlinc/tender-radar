const config = require('../config')
const KEY = 'radar_token'
const SESSION = 'radar_session'
const DEPT = 'radar_dept'

function token() {
  return wx.getStorageSync(KEY) || ''
}

function session() {
  return wx.getStorageSync(SESSION) || null
}

function deptId() {
  return wx.getStorageSync(DEPT) || ''
}

function clear() {
  wx.removeStorageSync(KEY)
  wx.removeStorageSync(SESSION)
}

function uuid() {
  return 'k' + Date.now().toString(36) + Math.random().toString(36).slice(2, 10)
}

function request(method, path, data, extra) {
  extra = extra || {}
  const header = { 'content-type': 'application/json' }
  const t = token()
  if (t) header.Authorization = 'Bearer ' + t
  if (extra.idem) header['Idempotency-Key'] = uuid()
  if (extra.ifMatch) header['If-Match'] = '"' + extra.ifMatch + '"'
  return new Promise((resolve, reject) => {
    wx.request({
      url: config.baseUrl + path,
      method: method,
      data: data || {},
      header: header,
      timeout: 20000,
      success(res) {
        if (res.statusCode === 401) {
          clear()
          wx.reLaunch({ url: '/pages/login/login' })
          reject({ code: 'LOGIN_REQUIRED', message: '登录已过期，请重新登录' })
          return
        }
        if (res.statusCode >= 400) {
          const body = res.data || {}
          reject({ code: body.code || 'HTTP_' + res.statusCode, message: body.message || '请求失败', body: body })
          return
        }
        resolve(res.data)
      },
      fail() {
        reject({ code: 'NETWORK', message: '网络不通，请检查手机信号后再试' })
      }
    })
  })
}

/**
 * 上传一段录音，换回文字（后端调腾讯云一句话识别）。
 * filePath 是 wx.getRecorderManager 录完给的临时路径。
 */
function transcribe(filePath, format, onProgress) {
  return new Promise(function (resolve, reject) {
    const header = {}
    const t = token()
    if (t) header.Authorization = 'Bearer ' + t
    header['Idempotency-Key'] = uuid()
    const task = wx.uploadFile({
      url: config.baseUrl + '/api/v1/transcriptions',
      filePath: filePath,
      name: 'audio',
      formData: { format: format || 'mp3' },
      header: header,
      timeout: 45000,
      success(res) {
        let body = {}
        try { body = JSON.parse(res.data || '{}') } catch (e) { body = {} }
        if (res.statusCode === 401) {
          clear()
          wx.reLaunch({ url: '/pages/login/login' })
          reject({ code: 'LOGIN_REQUIRED', message: '登录已过期，请重新登录' })
          return
        }
        if (res.statusCode >= 400) {
          reject({ code: body.code || 'HTTP_' + res.statusCode, message: body.message || '语音识别没成功' })
          return
        }
        resolve(body)
      },
      fail(res) {
        const msg = (res && res.errMsg) || ''
        // 域名白名单/证书/TLS 被拦时 wx 会走到这里，给出可执行的话
        if (/domain|合法域名|not in domain list/i.test(msg)) {
          reject({ code: 'DOMAIN_BLOCKED', message: '上传域名没在小程序后台放行' })
          return
        }
        if (/timeout/i.test(msg)) {
          reject({ code: 'TIMEOUT', message: '上传超时了，检查下手机信号' })
          return
        }
        reject({ code: 'NETWORK', message: '录音没传上去，检查下手机信号' })
      }
    })
    if (task && typeof task.onProgressUpdate === 'function' && typeof onProgress === 'function') {
      task.onProgressUpdate(function (p) { onProgress((p && p.progress) || 0) })
    }
  })
}

/**
 * 实时录音的一段 PCM（16k/16bit/单声道裸流）直接送识别。
 * uploadFile 只吃文件路径，所以先落到小程序临时目录再传；传完删掉，别把用户文件空间塞满。
 */
function transcribePcm(buffer) {
  return new Promise(function (resolve, reject) {
    if (!buffer || !buffer.byteLength) {
      reject({ code: 'EMPTY_AUDIO', message: '这段没声音' })
      return
    }
    const fs = wx.getFileSystemManager()
    const path = wx.env.USER_DATA_PATH + '/seg_' + Date.now() + '_' + Math.random().toString(36).slice(2, 6) + '.pcm'
    const drop = function () {
      try { fs.unlink({ filePath: path, fail() {} }) } catch (e) { /* 删不掉就算了 */ }
    }
    fs.writeFile({
      filePath: path,
      data: buffer,
      success() {
        transcribe(path, 'pcm').then(function (res) { drop(); resolve(res) },
          function (err) { drop(); reject(err) })
      },
      fail() {
        reject({ code: 'WRITE_FAIL', message: '这段音频没准备好，再说一次' })
      }
    })
  })
}

/** 裸 PCM 加 44 字节 WAV 头。整段兜底识别时用 wav，比裸流兼容性更好。 */
function pcmToWav(buffer) {
  const sampleRate = 16000
  const bytes = new Uint8Array(buffer)
  const wav = new ArrayBuffer(44 + bytes.length)
  const v = new DataView(wav)
  const str = function (off, text) { for (let i = 0; i < text.length; i++) v.setUint8(off + i, text.charCodeAt(i)) }
  str(0, 'RIFF')
  v.setUint32(4, 36 + bytes.length, true)
  str(8, 'WAVE')
  str(12, 'fmt ')
  v.setUint32(16, 16, true)
  v.setUint16(20, 1, true)          // PCM
  v.setUint16(22, 1, true)          // 单声道
  v.setUint32(24, sampleRate, true)
  v.setUint32(28, sampleRate * 2, true)
  v.setUint16(32, 2, true)
  v.setUint16(34, 16, true)
  str(36, 'data')
  v.setUint32(40, bytes.length, true)
  new Uint8Array(wav, 44).set(bytes)
  return wav
}

const api = {
  login: (login, password) =>
    request('POST', '/api/v1/wx/session', { login: login, password: password }),
  me: () => request('GET', '/api/v1/wx/session'),
  logout: () => request('POST', '/api/v1/wx/session/end', {}, { idem: true }),
  home: (dept) => request('GET', '/api/v1/wx/home' + (dept ? '?deptId=' + dept : '')),
  parse: (payload) => request('POST', '/api/v1/captures', payload, { idem: true }),
  transcribePcm: transcribePcm,
  pcmToWav: pcmToWav,
  transcribe: transcribe,
  commit: (id, version, body) =>
    request('POST', '/api/v1/captures/' + id + '/commit', body || {},
      { idem: true, ifMatch: version }),
  discard: (id, version) =>
    request('POST', '/api/v1/captures/' + id + '/discard', {}, { idem: true, ifMatch: version }),
  projects: (query) => request('GET', '/api/v1/projects?' + query),
  project: (id) => request('GET', '/api/v1/projects/' + id),
  claim: (id, version) =>
    request('POST', '/api/v1/projects/' + id + '/claim', {}, { idem: true, ifMatch: version })
}

module.exports = {
  token: token,
  session: session,
  deptId: deptId,
  saveToken: function (t) { wx.setStorageSync(KEY, t) },
  saveSession: function (s) { wx.setStorageSync(SESSION, s) },
  saveDept: function (d) { wx.setStorageSync(DEPT, d || '') },
  clear: clear,
  request: request,
  api: api,
  uuid: uuid
}
