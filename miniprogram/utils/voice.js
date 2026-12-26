/**
 * 语音转文字：优先用微信官方「同声传译」插件（免费、离线走微信通道）。
 *
 * 插件需要在微信公众平台后台手动添加：
 *   设置 → 第三方设置 → 插件管理 → 添加「微信同声传译」→ 拿到后把 app.json 里
 *   的 "plugins" 段补上（片段见 miniprogram/README.md）。
 * 未添加插件时本模块自动降级：页面提示「请手动输入」，不影响其它功能。
 */
const config = require('../config')

// 个人主体小程序在后台插件市场搜不到「微信同声传译」（按 AppID 也搜不到），
// 因此这里默认关闭插件调用：连 requirePlugin 都不执行，避免未在 app.json 声明插件时编译报错。
// 如果以后后台能成功添加插件：把下面改成 true，并在 app.json 补 "plugins" 段（片段见 README）。
const ENABLE_PLUGIN = false

let plugin = null
let manager = null
let tried = false

function available() {
  if (!ENABLE_PLUGIN) return false
  if (tried) return !!plugin
  tried = true
  try {
    plugin = requirePlugin('WechatSI')
  } catch (e) {
    plugin = null
  }
  return !!plugin
}

function recorder() {
  if (!available()) return null
  if (!manager) manager = plugin.getRecordRecognitionManager()
  return manager
}

/**
 * 开始录音识别。
 * opts: { onPartial(text), onFinal(text), onError(err), onStart() }
 * 返回 true 表示已进入录音态。
 */
function start(opts) {
  const m = recorder()
  if (!m) {
    opts.onError && opts.onError({ code: 'UNSUPPORTED', message: '语音插件未启用，请直接打字' })
    return false
  }
  m.onStart = () => opts.onStart && opts.onStart()
  m.onRecognize = (res) => opts.onPartial && opts.onPartial(res.result || '')
  m.onStop = (res) => {
    const text = (res && res.result) || ''
    if (text) opts.onFinal && opts.onFinal(text)
    else opts.onError && opts.onError({ code: 'NO_SPEECH', message: '没听清，再说一次或直接打字' })
  }
  m.onError = (err) => {
    const msg = (err && err.msg) || ''
    if (/cancel/i.test(msg)) return
    opts.onError && opts.onError({ code: 'RECORD_FAIL', message: msg || '录音失败，请重试' })
  }
  try {
    m.start({ duration: config.recordMs, lang: 'zh_CN' })
    return true
  } catch (e) {
    opts.onError && opts.onError({ code: 'RECORD_FAIL', message: '录音启动失败' })
    return false
  }
}

function stop() {
  const m = recorder()
  if (m) {
    try { m.stop() } catch (e) { /* 忽略重复停止 */ }
  }
}

module.exports = { available: available, start: start, stop: stop }
