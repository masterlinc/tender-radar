/* 电脑端语音：从 r1/static/index.html 抠出真实函数体，在 Node 里跑降采样 / 断句 / WAV 封装。
   目的是守住「浏览器自带识别」被彻底换掉之后，本机 PCM 这条链路的关键行为不退化。 */
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const HTML = path.resolve(__dirname, "../../r1/static/index.html");
const html = fs.readFileSync(HTML, "utf8");

let pass = 0, fail = 0;
const ok = (cond, name, extra) => {
  if (cond) { pass++; console.log("  ✓ " + name); }
  else { fail++; console.log("  ✗ " + name + (extra ? " → " + extra : "")); }
};

/* 从源码里按大括号配对取出一个函数声明 */
function grab(name) {
  const start = html.indexOf("function " + name + "(");
  if (start < 0) throw new Error("index.html 里找不到 function " + name);
  const open = html.indexOf("{", start);
  let depth = 0;
  for (let i = open; i < html.length; i++) {
    if (html[i] === "{") depth++;
    else if (html[i] === "}") {
      depth--;
      if (depth === 0) return html.slice(start, i + 1);
    }
  }
  throw new Error(name + " 大括号不配对");
}

const need = ["pcmToWav", "voiceJoin", "voiceCut", "voiceFeed"];
need.forEach(n => { try { grab(n); } catch (e) { console.log("  ✗ " + e.message); fail++; } });

const cStart = html.indexOf("const ASR_RATE = 16000");
const consts = cStart < 0 ? "" : html.slice(cStart, html.indexOf(";", cStart) + 1);
const blankVoice = {  quiet: 0,
  on: false, ctx: null, stream: null, node: null, src: null, rate: 16000,
  chunks: [], ms: 0, loud: 0, silent: 0, queue: [], busy: false,
  segs: 0, failed: 0, text: "", base: "", t0: 0, sec: null, bars: []
};

/* 拼一个最小运行环境：只留纯计算部分，绘制和上传用桩函数 */
const sandbox = `
${consts}
const voice = ${JSON.stringify(blankVoice)};
${need.map(grab).join("\n")}
let drawCalls = 0, pumpCalls = 0, lastRms = 0, maxRms = 0;
function voiceDraw(rms) { drawCalls++; lastRms = rms; maxRms = Math.max(maxRms, rms); }
function voicePump() { pumpCalls++; }
module.exports = { voice, pcmToWav, voiceJoin, voiceCut, voiceFeed,
                   stats: () => ({ drawCalls, pumpCalls, lastRms, maxRms }) };
`;
/* Node 的 Blob.arrayBuffer() 是异步的，测试里只要字节，用同步小替身 */
class MiniBlob {
  constructor(parts, opts) {
    this.parts = parts;
    this.type = (opts && opts.type) || "";
    this.size = parts.reduce((n, p) => n + (p.byteLength || p.length || 0), 0);
  }
  bytes() { return Buffer.from(new Uint8Array(this.parts[0])); }
}
const mod = { exports: {} };
vm.runInNewContext(sandbox, { module: mod, Blob: MiniBlob, DataView, Int16Array, Float32Array, Math, Date, console });
const api = mod.exports;
const { voice } = api;

/* 造一段 48k 浮点音：有声 1.2s（音量约 1200）+ 静音 0.6s */
/* 真机每回调只给 4096 个样本（约 85ms），测试也按同样粒度喂，才能验证「不停说会切段」 */
function feed(seconds, amp, rate) {
  const n = Math.round(seconds * rate);
  const chunk = 4096;
  for (let off = 0; off < n; off += chunk) {
    const len = Math.min(chunk, n - off);
    const buf = new Float32Array(len);
    for (let i = 0; i < len; i++) buf[i] = amp * Math.sin((off + i) / 6);
    api.voiceFeed(buf);
  }
}

console.log("W01 WAV 封装");
{
  const pcm = new Int16Array(16000);            // 1 秒静音
  const blob = api.pcmToWav(pcm, 16000);
  const buf = blob.bytes();
  ok(blob.size === 44 + 32000, "字节数 = 44 + 2×样本数", blob.size);
  ok(buf.slice(0, 4).toString() === "RIFF", "RIFF 头");
  ok(buf.slice(8, 12).toString() === "WAVE", "WAVE 标识");
  ok(buf.readUInt32LE(24) === 16000, "采样率 16000", buf.readUInt32LE(24));
  ok(buf.readUInt16LE(22) === 1, "单声道", buf.readUInt16LE(22));
  ok(buf.readUInt32LE(40) === 32000, "data 长度", buf.readUInt32LE(40));
}

console.log("W02 48k→16k 降采样");
{
  voice.chunks = []; voice.ms = 0; voice.loud = 0; voice.silent = 0; voice.rate = 48000;
  voice.queue.length = 0;
  api.voiceFeed(new Float32Array(48000 * 2));   // 2 秒 48k 静音
  const got = voice.chunks.reduce((a, c) => a + c.length, 0);
  ok(Math.abs(got - 32000) <= 40, "2 秒 48k 输入得到约 32000 个 16k 样本", got);
  ok(voice.chunks[0] instanceof Int16Array, "输出是 Int16Array");
  ok(voice.ms > 900, "累计时长按 16k 计算", Math.round(voice.ms));
}

console.log("W03 静音断句（说完一句停半秒就切一刀）");
{
  voice.chunks = []; voice.ms = 0; voice.loud = 0; voice.silent = 0;
  voice.queue.length = 0; voice.rate = 48000;
  api.voiceFeed(new Float32Array(48000 * 2));  // 先垫静音，模拟开录前的空白
  voice.chunks = []; voice.ms = 0; voice.loud = 0; voice.silent = 0;
  feed(1.2, 0.09, 48000);                      // 0.09×32767≈2950，明显高于阈值
  ok(voice.queue.length === 0, "还在说话时不切段", voice.queue.length);
  feed(0.7, 0, 48000);                         // 静音 0.7s > 520ms
  ok(voice.queue.length === 1, "停顿够长后切出一段", voice.queue.length);
  const seg = voice.queue[0];
  ok(seg.length > 16000 && seg.length < 24000, "段长约 1.2–1.4 秒（静音被裁掉）", seg.length);
  ok(voice.ms < 500, "切完从新的一段重新计时（只剩上一段尾部静音）", Math.round(voice.ms));
}

console.log("W04 叹气/噪音不送审，长话自动切段");
{
  voice.chunks = []; voice.ms = 0; voice.loud = 0; voice.silent = 0; voice.queue.length = 0;
  voice.rate = 48000;
  api.voiceFeed(new Float32Array(48000 * 0.2));      // 0.2s 静音
  api.voiceCut();
  ok(voice.queue.length === 0, "不足 0.3 秒的片段直接丢弃", voice.queue.length);
  voice.chunks = []; voice.ms = 0; voice.loud = 0; voice.silent = 0; voice.queue.length = 0;
  feed(6.4, 0.09, 48000);                             // 一直说不带停顿
  ok(voice.queue.length === 1, "不停说超过 6 秒强制切一段", voice.queue.length);
  ok(voice.queue[0].length <= 16000 * 6.3, "单段约 6 秒切一刀（块粒度 ±90ms）", voice.queue[0].length);
}

console.log("W05 全程没声音不上传（省额度、不返回空）");
{
  voice.chunks = []; voice.ms = 0; voice.loud = 0; voice.silent = 0; voice.queue.length = 0;
  voice.quiet = 0; voice.rate = 48000;
  feed(6.5, 0, 48000);                                  // 6.5 秒全静音，会触发一次强制切段
  ok(voice.queue.length === 0, "静音段不进上传队列", voice.queue.length);
  ok(voice.quiet >= 1, "记录了「没听到声音」次数", voice.quiet);
  feed(1.3, 0.09, 48000);                               // 再来一句正常说话
  feed(0.7, 0, 48000);
  ok(voice.queue.length === 1, "有声音后照常上传", voice.queue.length);
}

console.log("W06 声纹与上传桩");
{
  const s = api.stats();
  ok(s.drawCalls > 0, "每块音频都刷新声纹柱", s.drawCalls);
  ok(s.pumpCalls > 0, "切出片段后触发上传", s.pumpCalls);
  ok(s.maxRms > 1000, "音量是真算出来的（有声时 RMS 上千）", Math.round(s.maxRms));
}

console.log("\n" + (fail === 0 ? `全部通过 ${pass}/${pass}` : `未通过：${fail} 失败，${pass} 通过`));
process.exit(fail === 0 ? 0 : 1);
