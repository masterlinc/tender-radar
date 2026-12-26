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
let lastRec = null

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

/** onXxx 会叠加注册；先 off 再 on，保证一次录音只触发一次回调。 */
function bindOff(m, name) {
  try {
    const off = m['off' + name]
    if (typeof off === 'function') off.call(m)
  } catch (e) {
    /* 老基础库没有 off，忽略 */
  }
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

    // 看门狗：1.8 秒还没收到 onStart，说明麦克风没真正启动
    // （常见于系统权限被拒、被其它 App 占用、机型不支持），必须明确告诉用户
    let started = false
    const guard = setTimeout(function () {
      if (started) return
      active = false
      clearTicker()
      opts.onError && opts.onError({
        code: 'NO_START',
        message: '麦克风没启动：检查手机设置里微信的麦克风权限'
      })
    }, 1800)

    bindOff(m, 'Start')
    bindOff(m, 'Stop')
    bindOff(m, 'Error')

    m.onStart(function () {
      started = true
      clearTimeout(guard)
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
        opts.onError && opts.onError({ code: 'TOO_SHORT', message: '说得太短了，点完麦克风多说两秒' })
        return
      }
      lastRec = { filePath: path, duration: duration, format: 'mp3' }
      opts.onDone && opts.onDone(lastRec)
    })

    m.onError(function (err) {
      started = true
      clearTimeout(guard)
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
      started = true
      clearTimeout(guard)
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
  // 兜底：2.5 秒还没等到 onStop，解锁并说明，避免下次点麦克风完全没反应
  setTimeout(function () {
    if (!active) return
    active = false
    if (handlers && handlers.onError) {
      handlers.onError({ code: 'STOP_TIMEOUT', message: '这次录音没能正常结束，再点一下麦克风重来' })
    }
  }, 2500)
}

function recording() {
  return active
}

module.exports = {
  start: start,
  stop: stop,
  recording: recording,
  last: function () { return lastRec },
  forget: function () { lastRec = null },
  available: function () { return true }
}
