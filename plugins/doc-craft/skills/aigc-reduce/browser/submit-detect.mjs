// 整篇检测提交（维普 weipu / 知网 zhiwang 共用）
//
// 用法：
//   1. 修改下方 FILE 为待检测 docx 的绝对路径（正斜杠）
//   2. 修改 TYPE 为 "weipu" 或 "zhiwang"
//   3. ego-browser nodejs -e "await import('file:///<绝对路径>/plugins/doc-craft/skills/aigc-reduce/browser/submit-detect.mjs')"
//   4. 记下输出里的 user_doc_id，填入 poll-status.mjs 后运行
//
// 前提：ego-lite 浏览器已打开 https://kuaipaper.com/aigc-detection 且已登录

const fs = await import("node:fs/promises");
const task = await taskSpace(0);

const FILE = "<待检测 docx 的绝对路径，正斜杠>.docx"; // ← 改这里
const TYPE = "weipu"; // ← "weipu" 或 "zhiwang"

const tabs = await task.tabs();
const hit = tabs.find((t) => String(t.url || "").includes("kuaipaper"))
  || tabs.find((t) => t.active)
  || tabs[0];
const page = hit?.label ? task.page(hit.label) : await task.adopt(hit.page);

const buf = await fs.readFile(FILE);
const b64 = buf.toString("base64");
console.log({ file: FILE, KB: Math.round(buf.length / 1024), type: TYPE });

const res = await page.evaluate(async ({ b64, type }) => {
  const token = localStorage.getItem("token");
  const username = localStorage.getItem("username");
  const bin = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
  const fd = new FormData();
  fd.append("file", new Blob([bin], { type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document" }), "detect.docx");
  fd.append("FileName", "detect.docx");
  fd.append("username", username);
  fd.append("title", "detect");
  fd.append("author", "1");
  fd.append("detect_type", type);
  const r = await fetch("https://api.kuaipaper.com/v1/ai_detect_report", {
    method: "POST", headers: { Authorization: "Bearer " + token }, body: fd,
  });
  return JSON.parse(await r.text());
}, { b64, type: TYPE });

console.log(JSON.stringify(res, null, 2));
if (res.user_doc_id) {
  await fs.writeFile(new URL("./docid.txt", import.meta.url).pathname, res.user_doc_id, "utf8");
  console.log("doc_id 已写入 browser/docid.txt，下一步运行 poll-status.mjs");
} else if (res.error) {
  console.log("提交失败：" + res.error + "（通常是当日免费额度或点数用尽）");
}
