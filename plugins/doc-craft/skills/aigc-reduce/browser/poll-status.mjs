// 整篇检测结果轮询（每秒一次，单次调用远低于 page.evaluate 的 15s 超时）
//
// 用法：
//   1. 确认 browser/docid.txt 里有 submit-detect.mjs 写入的 user_doc_id
//   2. ego-browser nodejs -e "await import('file:///<绝对路径>/plugins/doc-craft/skills/aigc-reduce/browser/poll-status.mjs')"
//   3. 反复运行直到输出 "completed"；典型耗时 30~90 秒
//
// 结果解读：result 形如 "count:34972|ai_risk:3.32%|high:42|medium:0|low:1119|no:33811"
//   ai_risk = (high+medium+low)/count，三档全部计入；<5% 为达标

const fs = await import("node:fs/promises");
const task = await taskSpace(0);
const page = (await task.tabs()).find((t) => String(t.url || "").includes("kuaipaper"))
  ? task.page((await task.tabs()).find((t) => String(t.url || "").includes("kuaipaper")).label)
  : await task.adopt((await task.tabs())[0].page);

const docId = (await fs.readFile(new URL("./docid.txt", import.meta.url).pathname, "utf8")).trim();

const st = await page.evaluate(async (docId) => {
  const token = localStorage.getItem("token");
  const r = await fetch("https://api.kuaipaper.com/v1/docx/status", {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: "Bearer " + token },
    body: JSON.stringify({ user_doc_id: docId }),
  });
  return JSON.parse(await r.text());
}, docId);
console.log(JSON.stringify(st, null, 2));
