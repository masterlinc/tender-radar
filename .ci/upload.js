// 商机速记（标讯雷达·销售移动端）代码上传脚本
// 用法：node upload.js [版本号] [版本描述]
const ci = require('miniprogram-ci')
const path = require('path')

const ROOT = path.resolve(__dirname, '..')
const version = process.argv[2] || '0.1.0'
const desc = process.argv[3] || '首个体验版：登录/首页待办/语音录线索/线索详情'

const project = new ci.Project({
  appid: 'wx41a4adb3ba234c65',
  type: 'miniProgram',
  projectPath: path.join(ROOT, 'miniprogram'),
  privateKeyPath: path.join(__dirname, 'private.wx41a4adb3ba234c65.key'),
  ignores: ['node_modules/**/*', '.ci/**/*'],
})

;(async () => {
  const result = await ci.upload({
    project,
    version,
    desc,
    setting: {
      es6: true,
      es7: true,
      minify: true,
      codeProtect: false,
      autoPrefixWXSS: true,
      minifyWXML: true,
      minifyWXSS: true,
    },
    robot: 1,
    onProgressUpdate: (t) => {
      if (typeof t === 'string') console.log(t)
      else if (t && t._msg) console.log(t._msg)
    },
  })
  console.log('UPLOAD_OK', JSON.stringify({
    subPackageInfo: result.subPackageInfo,
    pluginInfo: result.pluginInfo,
    devtoolsVersion: result.devtoolsVersion,
  }))
})().catch((e) => {
  console.error('UPLOAD_FAIL', e && (e.message || e))
  if (e && e.errCode) console.error('errCode', e.errCode)
  process.exit(1)
})
