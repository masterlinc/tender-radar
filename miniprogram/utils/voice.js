/**
 * 语音转文字：录一段音 → 上传后端 → 腾讯云一句话识别 → 文字。
 *
 * 为什么不用微信「同声传译」插件：个人主体小程序在后台插件市场搜不到该插件，
 * 无法申请使用。改成自己录音 + 后端识别，既绕开插件限制，识别也在服务端统一。
 *
 * 用法：
 *   voice.start({ onTick(sec), onDone({ filePath, duration, format }), onError({ code, message }) })
 *   voice.stop()
 */
const config = require('../config')

const manager = (function () {
  let ins = null
  return function () {
    if (!ins) ins = wx.getRecorderManager()
    return ins
  }
})()

let startedAt = 0
let ticker = null
let active = false
let handlers = {}

function clearTicker() {
  if (ticker) {
    clearInterval(ticker)
    ticker = null
  }
}

/** 确认麦克风权限；已拒绝时引导去设置页。 */
function ensurePermission() {
  return new Promise(function (resolve) {
    wx.getSetting({
      success(res) {
        const auth = (res && res.authSetting) || {}
        if (auth['scope.record'] === true) return resolve(true)
        if (auth['scope.record'] === false) {
          wx.showModal({
            title: '需要麦克风权限',
            content: '说话录入要开麦克风。去设置里打开后，回来再按住说话。',
            confirmText: '去设置',
            success(r) {
              if (r.confirm) {
                wx.openSetting({ complete() { resolve(false) } })
              } else {
                resolve(false)
              }
            }
          })
          return
        }
        wx.authorize({
          scope: 'scope.record',
          success() { resolve(true) },
          fail() { resolve(false) }
        })
      },
      fail() { resolve(false) }
    })
  })
}

function start(opts) {
  opts = opts || {}
  if (active) return Promise.resolve(false)
  return ensurePermission().then(function (ok) {
    if (!ok) {
      opts.onError && opts.onError({ code: 'NO_PERMISSION', message: '没开麦克风权限，先用键盘打也行' })
      return false
    }
    const m = manager()
    handlers = opts
    active = true

    m.onStart(function () {
      startedAt = Date.now()
      clearTicker()
      ticker = setInterval(function () {
        if (opts.onTick) opts.onTick(Math.round((Date.now() - startedAt) / 1000))
      }, 500)
      opts.onStart && opts.onStart()
    })

    m.onStop(function (res) {
      active = false
      clearTicker()
      const path = res && res.tempFilePath
      const duration = res && res.duration ? Math.round(res.duration / 1000) : 0
      if (!path) {
        opts.onError && opts.onError({ code: 'NO_AUDIO', message: '没录上，再按一次' })
        return
      }
      if (duration < 1) {
        opts.onError && opts.onError({ code: 'TOO_SHORT', message: '说得太短了，按住多说两秒' })
        return
      }
      opts.onDone && opts.onDone({ filePath: path, duration: duration, format: 'mp3' })
    })

    m.onError(function (err) {
      active = false
      clearTicker()
      const msg = (err && err.errMsg) || ''
      if (/cancel/i.test(msg)) return
      opts.onError && opts.onError({ code: 'RECORD_FAIL', message: '录音失败，检查下麦克风或重试' })
    })

    try {
      m.start({
        duration: config.recordMs || 60000,
        format: 'mp3',
        sampleRate: 16000,
        numberOfChannels: 1,
        encodeBitRate: 48000
      })
    } catch (e) {
      active = false
      clearTicker()
      opts.onError && opts.onError({ code: 'RECORD_FAIL', message: '录音启动失败' })
      return false
    }
    return true
  })
}

function stop() {
  clearTicker()
  if (!active) return
  try {
    manager().stop()
  } catch (e) {
    /* 已经停了就不用再停 */
  }
}

function recording() {
  return active
}

module.exports = {
  start: start,
  stop: stop,
  recording: recording,
  available: function () { return true }
}
