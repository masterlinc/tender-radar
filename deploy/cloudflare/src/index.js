/**
 * 标讯雷达 · 边缘反向代理（Cloudflare Worker）
 *
 * 作用：把 https://radar.masterlinc.com/* 原样转发到腾讯云 CloudBase 云函数
 *      https://linc-env-d1gmhyggt886ca9d1-1411126719.ap-shanghai.app.tcloudbase.com/radar/*
 *
 * 站点本身就是按"根路径部署"写的（前端只给 /api/* 补子路径前缀，根部署时自动跳过），
 * 所以这里做一次前缀映射即可，前端无需改动。
 */

const UPSTREAM_ORIGIN =
  "https://linc-env-d1gmhyggt886ca9d1-1411126719.ap-shanghai.app.tcloudbase.com";
const UPSTREAM_PREFIX = "/radar";

export default {
  async fetch(request) {
    const url = new URL(request.url);

    // 健康检查（边缘自身，不打到云函数）
    if (url.pathname === "/__edge") {
      return new Response(
        JSON.stringify({ ok: true, edge: "radar-edge", upstream: UPSTREAM_ORIGIN + UPSTREAM_PREFIX }),
        { headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } }
      );
    }

    const targetUrl = UPSTREAM_ORIGIN + UPSTREAM_PREFIX + url.pathname + url.search;

    const headers = new Headers(request.headers);
    headers.delete("host");
    headers.set("X-Forwarded-Host", url.host);
    headers.set("X-Forwarded-Proto", "https");
    headers.set("X-Forwarded-For", request.headers.get("cf-connecting-ip") || "");

    // 关键：CloudBase 网关会给"浏览器导航级请求"（带 Sec-Fetch-Dest: document）插一层
    // "测试域名风险提醒"中间页。这里把这类头去掉，让访客直达应用。
    for (const h of ["sec-fetch-dest", "sec-fetch-mode", "sec-fetch-site", "sec-fetch-user", "upgrade-insecure-requests"]) {
      headers.delete(h);
    }

    const init = {
      method: request.method,
      headers,
      redirect: "manual", // 自己改写 Location，避免把 CloudBase 域名暴露给访客
    };
    if (!["GET", "HEAD"].includes(request.method)) {
      init.body = request.body;
    }

    let resp;
    try {
      resp = await fetch(targetUrl, init);
    } catch (err) {
      return new Response(
        `<!doctype html><meta charset="utf-8"><title>标讯雷达 · 暂时不可用</title>
         <div style="font:16px/1.8 -apple-system,'PingFang SC',sans-serif;max-width:520px;margin:80px auto;padding:0 20px">
         <h2 style="color:#b42318">标讯雷达暂时不可用</h2>
         <p>边缘节点无法连到后端服务，请稍后重试。</p>
         <p style="color:#6b7787">错误：${String((err && err.message) || err)}</p></div>`,
        { status: 502, headers: { "content-type": "text/html; charset=utf-8", "cache-control": "no-store" } }
      );
    }

    const outHeaders = new Headers(resp.headers);

    // CloudBase 网关会给所有响应加 content-disposition: attachment（会导致浏览器下载 JSON），去掉
    outHeaders.delete("content-disposition");
    // fetch 已自动解压，长度/编码头不再可信
    outHeaders.delete("content-length");
    outHeaders.delete("content-encoding");
    outHeaders.delete("transfer-encoding");

    // 重写跳转地址
    const loc = outHeaders.get("location");
    if (loc) {
      let next = loc;
      if (next.startsWith(UPSTREAM_ORIGIN)) next = next.slice(UPSTREAM_ORIGIN.length);
      if (next.startsWith(UPSTREAM_PREFIX)) next = next.slice(UPSTREAM_PREFIX.length) || "/";
      outHeaders.set("location", next);
    }

    return new Response(resp.body, {
      status: resp.status,
      statusText: resp.statusText,
      headers: outHeaders,
    });
  },
};
