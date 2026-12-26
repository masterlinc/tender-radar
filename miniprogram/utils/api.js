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

const api = {
  login: (login, password) =>
    request('POST', '/api/v1/wx/session', { login: login, password: password }),
  me: () => request('GET', '/api/v1/wx/session'),
  logout: () => request('POST', '/api/v1/wx/session/end', {}, { idem: true }),
  home: (dept) => request('GET', '/api/v1/wx/home' + (dept ? '?deptId=' + dept : '')),
  parse: (payload) => request('POST', '/api/v1/captures', payload, { idem: true }),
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
