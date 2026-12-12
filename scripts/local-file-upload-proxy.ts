import http from "node:http";
import https from "node:https";
import type { Plugin } from "vite";

/** Stream uploads while keeping an early upstream rejection intact. */
export function localFileUploadProxy(target?: string): Plugin {
  const install = (server: { middlewares: { use: (handler: (req: http.IncomingMessage, res: http.ServerResponse, next: () => void) => void) => void } }) => {
    if (!target) return;
    const endpoint = new URL(target);
    server.middlewares.use((req, res, next) => {
      if (req.method !== "POST" || req.url?.split("?")[0] !== "/api/agent/local-files") { next(); return; }
      let responseStarted = false;
      const upstream = (endpoint.protocol === "https:" ? https : http).request({
        protocol: endpoint.protocol, hostname: endpoint.hostname, port: endpoint.port,
        method: req.method, path: req.url, headers: req.headers,
      }, reply => {
        responseStarted = true;
        res.writeHead(reply.statusCode || 502, reply.headers);
        reply.on("error", () => res.destroy());
        reply.pipe(res);
        // The backend can reject Content-Length before consuming the upload.
        // Stop forwarding and drain the client stream without buffering it.
        if ((reply.statusCode || 0) >= 400) { req.unpipe(upstream); req.resume(); }
      });
      upstream.on("error", () => {
        // A write reset after response headers belongs to the rejected upload,
        // not the independent response stream. Do not replace its JSON with 500.
        if (responseStarted) return;
        if (!res.headersSent) res.writeHead(502, { "Content-Type": "application/json", "Cache-Control": "no-store" });
        res.end(JSON.stringify({ detail: { code: "proxy_unavailable", message: "文件服务连接失败，请重试。" } }));
      });
      req.on("aborted", () => upstream.destroy());
      res.on("close", () => { if (!res.writableFinished) upstream.destroy(); });
      req.pipe(upstream);
    });
  };
  return { name: "local-file-upload-proxy", configureServer: install, configurePreviewServer: install };
}
