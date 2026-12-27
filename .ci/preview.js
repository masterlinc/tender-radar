// 生成「预览二维码」：不用登录微信后台，CI 私钥直接出码，扫码就能打开当前上传的代码。
// 用法：node preview.js [输出图片路径] [页面路径]
// 注意：预览码有效期约 25 分钟，且只有项目开发者/体验成员能扫。
const ci = require('miniprogram-ci')
const path = require('path')

const ROOT = path.resolve(__dirname, '..')
const out = process.argv[2] || '/tmp/radar_preview_qr.png'
const pagePath = process.argv[3] || 'pages/index/index'

const project = new ci.Project({
  appid: 'wx41a4adb3ba234c65',
  type: 'miniProgram',
  projectPath: path.join(ROOT, 'miniprogram'),
  privateKeyPath: path.join(__dirname, 'private.wx41a4adb3ba234c65.key'),
  ignores: ['node_modules/**/*', '.ci/**/*'],
})

;(async () => {
  const result = await ci.preview({
    project,
    desc: '商机速记预览：实时语音 + 首屏提速',
    setting: {
      es6: true,
      es7: true,
      minify: true,
      codeProtect: false,
      autoPrefixWXSS: true,
      minifyWXML: true,
      minifyWXSS: true,
    },
    qrcodeFormat: 'image',
    qrcodeOutputDest: out,
    pagePath,
    robot: 1,
    onProgressUpdate: (t) => {
      if (typeof t === 'string') console.log(t)
      else if (t && t._msg) console.log(t._msg)
    },
  })
  console.log('PREVIEW_OK', JSON.stringify({ out, pagePath }))
})().catch((e) => {
  console.error('PREVIEW_FAIL', e && (e.message || e))
  if (e && e.errCode) console.error('errCode', e.errCode)
  process.exit(1)
})
