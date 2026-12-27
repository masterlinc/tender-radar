const store = require('../../utils/api')
const voice = require('../../utils/voice')

const MODES = [
  { k: 'lead', t: '商机' },
  { k: 'account', t: '客户' },
  { k: 'visit', t: '拜访' },
  { k: 'contact', t: '联系人' },
  { k: 'progress', t: '进展' }
]

const KIND = {
  document: '获取文件', signup: '报名', visit: '踏勘', visit_followup: '回访', deposit: '保证金',
  submit: '递交', need: '需求时间', other: '其他'
}

const ISSUE = {
  NO_DATE: '没识别到时间节点，可补一句「12月20日报名」',
  MULTIPLE_DATES: '识别到多个日期，保存前扫一眼节点',
  MISSING_UNIT: '没识别到采购单位，可手动补',
  LINK_UNVERIFIED: '链接未核实，建议补单位名',
  DUPLICATE_PROJECT: '系统里有疑似同一条线索',
  CONTACT_CHOICE: '联系人请手动确认',
  MISSING_ACCOUNT: '需要先关联客户'
}

// ---- 实时录音用的小工具 ----
// 16k/16bit/单声道：1 毫秒 = 32 字节；2KB 一帧 ≈ 64ms
const BYTES_PER_MS = 32
const VOICE_RMS = 700       // 音量门限，超过就算在说话
const SILENCE_MS = 520      // 停这么久就断句（太短会把一句话切碎，太长字出来慢）
const MIN_SEG_MS = 1000     // 一句话识别要求至少 1 秒，不够的段不发
const MAX_SEG_MS = 5000     // 一直说不停时每 5 秒强制断一次（160 KiB，4G 传得动）

function pcmRms(buf) {
  const v = new Int16Array(buf)
  let sum = 0
  let n = 0
  for (let i = 0; i < v.length; i += 4) {      // 抽样算，省电
    const x = v[i] / 32768
    sum += x * x
    n++
  }
  return Math.round(Math.sqrt(sum / Math.max(1, n)) * 32768)
}

function concatPcm(list) {
  let len = 0
  for (let i = 0; i < list.length; i++) len += list[i].byteLength
  const out = new Uint8Array(len)
  let off = 0
  for (let i = 0; i < list.length; i++) {
    out.set(new Uint8Array(list[i]), off)
    off += list[i].byteLength
  }
  return out.buffer
}

/** 由音量生成 24 根柱子（中间高两边低），看起来才像声纹 */
function waveOf(level) {
  const out = []
  const base = Math.max(6, Math.min(100, Math.round(level / 32768 * 220)))
  for (let i = 0; i < 24; i++) {
    const dist = Math.abs(i - 11.5) / 11.5
    const h = base * (1 - dist * 0.65) * (0.6 + Math.random() * 0.8)
    out.push(Math.max(6, Math.min(100, Math.round(h))))
  }
  return out
}

function day(iso) {
  if (!iso) return ''
  const m = String(iso).match(/^(\d{4})-(\d{2})-(\d{2})/)
  if (m) return Number(m[2]) + '/' + Number(m[3])
  const d = new Date(iso)
  if (isNaN(d.getTime())) return ''
  return (d.getMonth() + 1) + '/' + d.getDate()
}

Page({
  data: {
    modes: MODES,
    mode: 'lead',
    text: '',
    recording: false,
    phase: 'idle',      // idle | starting | recording | uploading
    recordSec: 0,
    uploading: false,
    progress: 0,
    errorCode: '',
    lastRec: null,
    bars: [],
    levels: [],
    live: '',          // 边录边出的字
    segCount: 0,       // 已经上屏几句
    pending: 0,        // 还在识别的句数
    partial: '',
    busy: false,
    voiceOk: true,
    inputFocus: false,
    voiceHint: '',
    error: '',
    projectTitle: '',
    draft: null,
    edit: {},
    milestones: [],
    issueList: [],
    dup: null,
    acct: null,        // 已确认关联的客户
    acctCands: [],     // 和已录客户重名/相近的候选，让用户点一下
    acctNew: false,    // 明确当新客户建
    acctSkip: false,   // 明确不挂客户
    savedFalse: true
  },

  onLoad(query) {
    this.projectId = (query && query.projectId) || ''
    if (this.projectId) {
      // 从详情点「记进展」进来，得让人看见是在给哪条线索补
      this.setData({ mode: 'progress' })
      const self = this
      store.api.project(this.projectId).then(function (p) {
        self.setData({ projectTitle: (p && p.title) || '' })
      }).catch(function () { /* 拿不到标题不影响记进展 */ })
    }
    // 声纹波形：24 根柱子，每根延迟/周期不同才像真波形
    const bars = []
    for (let i = 0; i < 24; i++) bars.push(i)
    const levels = []
    for (let i = 0; i < 24; i++) levels.push(10)
    this.setData({ voiceOk: voice.available(), bars: bars, levels: levels })
  },

  pickMode(e) {
    this.setData({ mode: e.currentTarget.dataset.k, draft: null, issueList: [], milestones: [], dup: null })
  },

  onText(e) {
    this.setData({ text: e.detail.value, voiceHint: '' })
  },

  onBlur() {
    this.setData({ inputFocus: false })
  },

  // 说话录入：边说边出字。
  // 录音用 PCM 分片 → 停顿半秒就断一句 → 这句单独送识别 → 立刻上屏，
  // 不必等整段说完。松手后把最后半句补上，再统一走一次 AI 识别。
  toggleVoice() {
    const self = this
    const d = this.data
    if (d.phase === 'uploading') return
    if (d.phase === 'recording') {
      this.setData({ phase: 'finishing' })   // 防止连点重复 stop
      voice.stop()
      return
    }
    this.setData({
      phase: 'starting', recording: false, recordSec: 0,
      error: '', errorCode: '', progress: 0, partial: '',
      live: '', segCount: 0, pending: 0
    })
    this._chunks = []
    this._vad = null
    this._queue = Promise.resolve()
    this._pending = 0
    this._segFail = ''
    this._lastLv = 0

    voice.startRealtime({
      onStart() {
        self.setData({ phase: 'recording', recording: true, recordSec: 0 })
      },
      onTick(sec) {
        if (sec !== self.data.recordSec) self.setData({ recordSec: sec })
      },
      onFrame(buf) { self.onFrame(buf) },
      onStop() { self.finishRealtime() },
      onError(err) {
        self.setData({
          phase: 'idle', recording: false, recordSec: 0,
          errorCode: (err && err.code) || '',
          error: (err && err.message) || '录音失败'
        })
      }
    })
  },

  // 每收到一小片声音：算音量画声纹、判断有没有在说话、停顿够久就断句发出去
  onFrame(buf) {
    const self = this
    if (!this._chunks) this._chunks = []
    this._chunks.push(buf)

    const rms = pcmRms(buf)
    const now = Date.now()
    if (now - this._lastLv > 110) {
      this._lastLv = now
      this.setData({ levels: waveOf(rms) })
    }

    const st = this._vad || (this._vad = { speaking: false, from: 0, voicems: 0, silence: 0 })
    const ms = Math.round(buf.byteLength / BYTES_PER_MS)

    if (rms > VOICE_RMS) {
      if (!st.speaking) {
        st.speaking = true
        st.from = this._chunks.length - 1
        st.voicems = 0
        st.silence = 0
      }
      st.voicems += ms
      st.silence = 0
    } else if (st.speaking) {
      st.silence += ms
      st.voicems += ms
    }

    if (st.speaking && st.silence >= SILENCE_MS && st.voicems >= MIN_SEG_MS) {
      this.cutSegment()
    } else if (st.speaking && st.voicems >= MAX_SEG_MS) {
      this.cutSegment()
    }
  },

  // 把 [from, 末尾] 这段声音切出去排队识别，游标归零等下一句
  cutSegment() {
    const st = this._vad
    if (!st || !st.speaking) return
    const to = this._chunks.length
    if (to > st.from) {
      const seg = concatPcm(this._chunks.slice(st.from, to))
      if (seg.byteLength >= MIN_SEG_MS * BYTES_PER_MS) this.enqueue(seg)
    }
    st.speaking = false
    st.from = to
    st.voicems = 0
    st.silence = 0
  },

  // 排队串行识别：一句一句发，避免同时打太多请求被限流
  enqueue(buf) {
    const self = this
    this._pending += 1
    this.setData({ pending: this._pending })
    this._queue = this._queue.then(function () {
      return store.api.transcribePcm(buf)
    }).then(function (res) {
      const got = String((res && res.text) || '').trim()
      if (got) self.appendLive(got)
    }).catch(function (err) {
      // 某一句失败不打断整段，最后统一兜底
      self._segFail = (err && err.message) || '这句没识别出来'
    }).then(function () {
      self._pending = Math.max(0, self._pending - 1)
      self.setData({ pending: self._pending })
    })
  },

  appendLive(text) {
    const live = String(this.data.live || '')
    const next = live ? live + '，' + text : text
    const prev = String(this.data.text || '').replace(/[\s，,。；;]+$/, '')
    this.setData({
      live: next,
      segCount: this.data.segCount + 1,
      text: prev ? prev + '，' + text : text,
      voiceHint: '',
      error: ''
    })
  },

  // 松手：补最后半句 → 等全部句子上屏 → 一句都没出来就用整段兜底
  finishRealtime() {
    const self = this
    const st = this._vad
    if (st && st.speaking) {
      const to = (this._chunks || []).length
      if (to > st.from) {
        const seg = concatPcm(this._chunks.slice(st.from, to))
        if (seg.byteLength >= 400 * BYTES_PER_MS) this.enqueue(seg)
      }
    }
    this._vad = null
    this.setData({ phase: 'uploading', uploading: true, recording: false, progress: 1 })

    this._queue.then(function () {
      if (String(self.data.live || '').trim()) return null
      // 全程没切出有效句子（说得很轻、或设备音量门限偏高）：整段加 WAV 头再识别一次
      const all = concatPcm(self._chunks || [])
      if (all.byteLength < MIN_SEG_MS * BYTES_PER_MS) {
        return Promise.reject({ code: 'TOO_SHORT', message: '说得太短了，多说两秒' })
      }
      return store.api.transcribePcm(store.api.pcmToWav(all)).then(function (res) {
        const got = String((res && res.text) || '').trim()
        if (got) self.appendLive(got)
      })
    }).then(function () {
      const got = String(self.data.live || '').trim()
      const err = String(self.data.error || '')
      self.setData({ phase: 'idle', uploading: false, recording: false, progress: 0 })
      if (!got) {
        self.setData({ error: err || self._segFail || '没听清，再说一遍或直接打字' })
        return
      }
      self.parse()
    }).catch(function (e) {
      const msg = (e && e.message) || self._segFail || '这段没转成文字，直接打字也行'
      self.setData({ phase: 'idle', uploading: false, recording: false, progress: 0, error: msg })
    })
  },

  // 上传并转写；失败时把那段录音留着，可以直接重传，不用重说
  upload(rec) {
    const self = this
    this.setData({
      phase: 'uploading', uploading: true, recording: false,
      recordSec: 0, progress: 1, error: '', errorCode: ''
    })
    store.api.transcribe(rec.filePath, rec.format, function (p) {
      self.setData({ progress: Math.max(1, Math.min(99, p)) })
    })
      .then((res) => {
        const got = String(res.text || '').trim()
        if (!got) {
          self.setData({ phase: 'idle', uploading: false, progress: 0, error: '没听清，再说一遍或直接打字' })
          return
        }
        const prev = String(self.data.text || '').replace(/[。；;，,\s]+$/, '')
        self.setData({
          phase: 'idle', uploading: false, progress: 100,
          text: prev ? prev + '。' + got : got,
          lastRec: null
        })
        voice.forget()
        self.parse()
      })
      .catch((err) => {
        self.setData({
          phase: 'idle', uploading: false, progress: 0,
          lastRec: rec,
          errorCode: (err && err.code) || 'UNKNOWN',
          error: (err && err.message) || '这段录音没转成文字，直接打字也行'
        })
      })
  },

  retryUpload() {
    const rec = this.data.lastRec || voice.last()
    if (!rec) {
      this.setData({ error: '刚才那段录音已经不在了，重新说一次', errorCode: '', lastRec: null })
      return
    }
    this.upload(rec)
  },

  parse() {
    const text = (this.data.text || '').trim()
    if (text.length < 4) {
      this.setData({ error: '先说一句，或打几个字' })
      return
    }
    const self = this
    this.setData({ busy: true, error: '', draft: null })
    const payload = { mode: this.data.mode, rawText: text, deptId: store.deptId() || undefined }
    if (this.projectId) payload.projectId = this.projectId
    store.api.parse(payload)
      .then((res) => {
        const f = res.fields || {}
        const edit = {
          title: f.title || '',
          accountName: f.accountName || '',
          contactName: f.contactName || '',
          phone: f.phone || '',
          amountYuan: f.amountFen ? String(Math.round(f.amountFen / 100)) : ''
        }
        const milestones = (f.milestones || []).slice(0, 4).map((m) => ({
          kind: KIND[m.kind] || m.kind,
          when: day(m.dueAt || m.dateDay) || '待定',
          phrase: m.rawPhrase || ''
        }))
        const issueList = (res.issues || []).map((c) => ISSUE[c] || c)
        const dup = (res.projectCandidates || [])[0] || null

        // 客户重名：系统里已经有这家就必须让用户点一下，否则保存时后端会 409
        // 「存在相近客户」——用户看到的就是「点了没反应」。
        const acctName = String(edit.accountName || '').trim()
        const cands = (res.accountCandidates || []).slice(0, 3)
        const same = cands.filter((c) => String((c && c.name) || '').trim() === acctName)
        // 只有一个候选（重名或写法不同）就先替用户挂上，省一次点按；多个才让他选
        const picked = same.length === 1 ? same[0] : (cands.length === 1 ? cands[0] : null)
        self.setData({
          busy: false, draft: res, edit: edit, milestones: milestones,
          issueList: issueList, dup: dup,
          acct: picked,
          acctCands: picked ? [] : cands,
          acctNew: false, acctSkip: false
        })
      })
      .catch((err) => self.setData({ busy: false, error: err.message || '识别失败' }))
  },

  onField(e) {
    const key = e.currentTarget.dataset.field
    const edit = Object.assign({}, this.data.edit)
    edit[key] = e.detail.value
    const patch = { edit: edit }
    if (key === 'accountName') {
      // 名字改了，之前选的关联可能就不对了，重新按新名字匹配一次
      const name = String(e.detail.value || '').trim()
      const cands = this.data.acctCands || []
      const same = cands.filter((c) => String((c && c.name) || '').trim() === name)
      patch.acct = same.length === 1 ? same[0] : null
      patch.acctNew = false
      patch.acctSkip = false
    }
    this.setData(patch)
  },

  pickAccount(e) {
    const c = (this.data.acctCands || [])[Number(e.currentTarget.dataset.i)]
    if (!c) return
    this.setData({ acct: c, acctCands: [], acctNew: false, acctSkip: false, error: '' })
  },

  clearAccount() {
    const a = this.data.acct
    this.setData({ acct: null, acctCands: a ? [a] : [], acctNew: false, acctSkip: false })
  },

  asNewAccount() {
    this.setData({ acct: null, acctCands: [], acctNew: true, acctSkip: false, error: '' })
  },

  skipAccount() {
    this.setData({ acct: null, acctCands: [], acctNew: false, acctSkip: true, error: '' })
  },

  _body() {
    const e = this.data.edit
    const fields = {}
    if (e.title) fields.title = e.title
    if (e.accountName) fields.accountName = e.accountName
    if (e.contactName) fields.contactName = e.contactName
    if (e.phone) fields.phone = e.phone
    const yuan = Number(e.amountYuan)
    if (e.amountYuan && !isNaN(yuan) && yuan > 0) fields.amountFen = Math.round(yuan * 100)
    const body = { fields: fields }
    const d = this.data
    if (d.acct && d.acct.id) { body.accountId = d.acct.id; body.accountAction = 'link' }
    else if (d.acctNew) body.accountAction = 'create'
    else if (d.acctSkip) body.accountAction = 'skip'
    return body
  },

  // 静默认领：失败了不影响保存结果，只是项目仍留在公共池
  claimMine(pid) {
    store.api.project(pid).then(function (p) {
      if (p && !p.ownerId) return store.api.claim(pid, p.version)
    }).catch(function () {})
  },

  save() {
    const d = this.data.draft
    if (!d) return
    if ((this.data.acctCands || []).length) {
      this.setData({ error: '这家客户系统里已经有：先点「关联它」，或者点「当新客户」' })
      return
    }
    const self = this
    this.setData({ busy: true, error: '' })
    store.api.commit(d.id, d.version, this._body())
      .then((receipt) => {
        self.setData({ busy: false })
        const pid = (receipt && receipt.projectId) || ''
        // 自己录的立刻归自己，省得还要去“认领”一遍
        if (pid) self.claimMine(pid)
        wx.showToast({ title: '已存下', icon: 'success' })
        setTimeout(function () {
          if (pid && !self.projectId) {
            // 新建的线索：直接打开刚存的这条，不用再回列表里翻
            wx.redirectTo({ url: '/pages/lead/lead?id=' + pid })
          } else {
            wx.navigateBack({ delta: 1 })
          }
        }, 700)
      })
      .catch((err) => {
        const msg = err.message || '保存失败'
        self.setData({ busy: false, error: msg })
        if (err.code === 'AMBIGUOUS_ACCOUNT') {
          self.setData({ error: '这家客户系统里已经有：换个更准的名字，或重新识别后点「关联它」' })
        }
        if (err.code === 'NEED_DETAIL') {
          wx.showModal({ title: '还差一句', content: msg, showCancel: false, confirmText: '我再说一遍' })
        }
      })
  },

  appendExisting() {
    const d = this.data.draft
    const dup = this.data.dup
    if (!d || !dup) return
    const self = this
    this.setData({ busy: true, error: '' })
    const body = this._body()
    body.duplicate = 'append'
    body.duplicateId = dup.id
    store.api.commit(d.id, d.version, body)
      .then(() => {
        self.setData({ busy: false })
        wx.showToast({ title: '已追加进展', icon: 'success' })
        setTimeout(() => { wx.navigateBack({ delta: 1 }) }, 700)
      })
      .catch((err) => self.setData({ busy: false, error: err.message || '追加失败' }))
  },

  reset() {
    const d = this.data.draft
    if (d) store.api.discard(d.id, d.version).catch(() => {})
    this.setData({ text: '', draft: null, edit: {}, milestones: [], issueList: [], dup: null, error: '', partial: '' })
  },

  onUnload() {
    if (this.data.recording) voice.stop()
    const d = this.data.draft
    if (d) store.api.discard(d.id, d.version).catch(() => {})
  }
})
