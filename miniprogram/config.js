/**
 * 小程序配置：只改这一个文件就能指向不同环境。
 *
 * - 正式：https://radar.masterlinc.com
 * - 本地联调（Flask 起在 8000）：http://127.0.0.1:8000，并在开发者工具里勾选
 *   「详情 → 本地设置 → 不校验合法域名、web-view、TLS 版本以及 HTTPS 证书」
 * 注意：真机预览必须使用已在工信部备案的域名，否则微信会拦截请求。
 */
const ENV = 'prod' // 'prod' | 'dev'

const BASE = {
  prod: 'https://radar.masterlinc.com',
  dev: 'http://127.0.0.1:8000'
}

module.exports = {
  env: ENV,
  baseUrl: BASE[ENV],
  // 一次说多久（毫秒），超过自动结束
  recordMs: 60000
}
