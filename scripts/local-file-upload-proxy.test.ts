// @vitest-environment node
import http from "node:http";
import { afterEach, expect, it } from "vitest";
import { localFileUploadProxy } from "./local-file-upload-proxy";
const servers: http.Server[] = [];
afterEach(async () => { await Promise.all(servers.splice(0).map(server => new Promise<void>(resolve => { server.closeAllConnections(); server.close(() => resolve()); }))); });
async function listen(handler: http.RequestListener) {
  const server = http.createServer(handler); servers.push(server);
  await new Promise<void>(resolve => server.listen(0, "127.0.0.1", resolve));
  return `http://127.0.0.1:${(server.address() as import("node:net").AddressInfo).port}`;
}
it("preserves a complete early 413 during a streamed upload and accepts the next file", async () => {
  const body = JSON.stringify({ detail: { code: "file_too_large", message: "TXT 上限 2 MiB" } });
  const target = await listen((req, res) => {
    if (Number(req.headers["content-length"]) > 2*1048576) { res.writeHead(413, { "Content-Type":"application/json", "Content-Length":Buffer.byteLength(body) }); res.end(body); return; }
    let size=0; req.on("data", chunk => { size+=chunk.length; }); req.on("end", () => { res.writeHead(202);res.end(JSON.stringify({ size })); });
  });
  let middleware: http.RequestListener;
  const plugin = localFileUploadProxy(target);
  (plugin.configureServer as Function)({ middlewares: { use: (handler: http.RequestListener) => { middleware=handler; } } });
  const proxy = await listen((req,res) => middleware(req,res));
  const rejected = await fetch(proxy+"/api/agent/local-files?filename=over.txt", { method:"POST", body:Buffer.alloc(2*1048576+1,120) });
  expect(rejected.status).toBe(413); expect(await rejected.text()).toBe(body);
  const accepted=await fetch(proxy+"/api/agent/local-files?filename=valid.txt",{method:"POST",body:"valid"});
  expect(accepted.status).toBe(202); expect(await accepted.json()).toEqual({size:5});
});
