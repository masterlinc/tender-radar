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

const api = {
  login: (login, password) =>
    request('POST', '/api/v1/wx/session', { login: login, password: password }),
  me: () => request('GET', '/api/v1/wx/session'),
  logout: () => request('POST', '/api/v1/wx/session/end', {}, { idem: true }),
  home: (dept) => request('GET', '/api/v1/wx/home' + (dept ? '?deptId=' + dept : '')),
  parse: (payload) => request('POST', '/api/v1/captures', payload, { idem: true }),
  commit: (id, version, body) =>
    request('POST', '/api/v1/captures/' + id + '/commit', body || {},
      { idem: true, ifMatch: version }),
  discard: (id, version) =>
    request('POST', '/api/v1/captures/' + id + '/discard', {}, { idem: true, ifMatch: version }),
  projects: (query) => request('GET', '/api/v1/projects?' + query),
  project: (id) => request('GET', '/api/v1/projects/' + id)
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
