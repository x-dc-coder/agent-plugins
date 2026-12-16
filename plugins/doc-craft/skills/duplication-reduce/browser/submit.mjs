// PaperYY 至尊版免费查重：DOCX 上传（推荐验收）或粘贴纯文本（同口径对照）
//
// 用法：
//   1. 复制 config.example.json 为 config.json，填写 mode/file/textFile/title/author。
//   2. 确保 ego-browser 的浏览器已登录 PaperYY，且有当日免费额度。
//   3. ego-browser nodejs -e "await import('file:///<绝对路径>/plugins/doc-craft/skills/duplication-reduce/browser/submit.mjs')"
//   4. 脚本只接受结算总费用 0.00 元；遇到收费、额度耗尽、验证码会报错并保留页面供人工处理。
//
// 说明：本脚本整理自 2026-12-16 在 PaperYY 上实际跑通的提交流程（粘贴模式与新账号 DOCX 上传）。
// 页面结构变更时，按报错位置更新选择器；任何收费项目都不会自动支付。

import fs from 'node:fs';

const CONFIG_URL = new URL('./config.json', import.meta.url);
const RESULT_URL = new URL('./last-result.json', import.meta.url);
if (!fs.existsSync(CONFIG_URL)) {
  console.error('缺少 browser/config.json：先复制 config.example.json 再填写。');
  process.exit(2);
}
const cfg = JSON.parse(fs.readFileSync(CONFIG_URL, 'utf8'));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
if (!cfg.space || !cfg.title) throw new Error('config 需要 space 与 title');
if (!['docx', 'text'].includes(cfg.mode)) throw new Error('mode 只能是 docx 或 text');
if (cfg.mode === 'docx' && !fs.existsSync(cfg.file)) throw new Error('DOCX 不存在：' + cfg.file);
if (cfg.mode === 'text' && !fs.existsSync(cfg.textFile)) throw new Error('文本不存在：' + cfg.textFile);

// ---------- 任务空间 ----------
const spaces = await listTaskSpaces();
const existing = spaces.find((s) => s.name === cfg.space);
let task;
if (!existing) task = await createTaskSpace(cfg.space);
else if (existing.ownership === 'agent' || existing.ownership === 'agentDelegatedToUser') task = await useTaskSpace(cfg.space);
else throw new Error('同名空间由用户控制，请换一个 space 名称：' + cfg.space);
const page = task.page('p1');

async function finishTask() {
  if (!cfg.keepOpen) await task.finish({ keep: [] });
}

// ---------- 1. 提交表单 ----------
await page.goto('https://www.paperyy.com/member_new/thesis/post.aspx');
await sleep(2500);
const pre = await page.evaluate(() => ({
  url: location.href,
  quota: [...document.querySelectorAll('.submit-quota-status')].map((e) => e.textContent.trim()),
}));
console.log('提交页', JSON.stringify(pre));
if (cfg.dryRun) {
  console.log('dryRun=true：只验证登录态、额度与页面可达，不填写、不上传、不提交。');
  await finishTask();
  process.exit(0);
}

let clickReceipt;
if (cfg.mode === 'text') {
  const text = fs.readFileSync(cfg.textFile, 'utf8');
  await page.evaluate(() => {
    const t = document.querySelector('#txtContent');
    if (t && !t.offsetParent) document.querySelector('.up-tab .paste-text')?.click();
  });
  await sleep(500);
  await page.fill('#txtTitle', cfg.title);
  if (cfg.author) await page.fill('#txtAuthor', cfg.author);
  await page.evaluate(({ text }) => {
    const t = document.querySelector('#txtContent');
    const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(t), 'value').set;
    setter.call(t, text);
    for (const ev of ['input', 'keyup', 'change']) t.dispatchEvent(new Event(ev, { bubbles: true }));
  }, { text });
  await sleep(600);
  const st = await page.evaluate(() => {
    const b = document.querySelector('#btnSubmit2');
    return { disabled: b?.disabled, chars: document.querySelector('#txtWordCount')?.value, visible: !!b?.getBoundingClientRect().width };
  });
  console.log('粘贴模式状态', JSON.stringify(st));
  if (!st.visible || st.disabled) throw new Error('粘贴表单未就绪（额度/字段/页面结构可能变化）');
  clickReceipt = await page.click('#btnSubmit2');
} else {
  // 上传模式：文件 input 在 frm_upload1 同源 iframe 内，通过 accessibility ref 设置
  const snap = await page.snapshot();
  const iframeLine = snap.split('\n').find((l) => l.includes('iframe') && l.includes('PostUpload.aspx'));
  if (!iframeLine) throw new Error('未找到上传 iframe');
  const rootRef = '@' + iframeLine.match(/\[ref=(\d+)/)[1];
  const sub = await page.snapshot({ scope: 'subtree', root: rootRef });
  const ref = sub.match(/textbox \[ref=(\d+)\]/)?.[1];
  if (!ref) throw new Error('未找到文件 input');
  await page.setInputFiles('@' + ref, [cfg.file]);
  let uploaded = false;
  for (let i = 0; i < 40; i++) {
    await sleep(1500);
    const f = await page.evaluate(() => {
      const fr = document.querySelector('#frm_upload1');
      try { return fr.contentDocument.body.innerText.replace(/\s+/g, ' '); } catch { return ''; }
    });
    if (f.includes('上传成功')) { uploaded = true; break; }
  }
  if (!uploaded) throw new Error('DOCX 上传未在等待时间内完成');
  await page.evaluate(({ title, author }) => {
    const d = document.querySelector('#frm_upload1').contentDocument;
    const ti = d.querySelector('#txtTitle1');
    const au = d.querySelector('#txtAuthor1');
    ti.value = title;
    if (au) au.value = author || '';
    for (const el of [ti, au].filter(Boolean)) {
      for (const ev of ['input', 'keyup', 'change']) el.dispatchEvent(new Event(ev, { bubbles: true }));
    }
  }, { title: cfg.title, author: cfg.author || '' });
  await sleep(500);
  const st = await page.evaluate(() => {
    const b = document.querySelector('#btnSubmit1');
    return { disabled: b?.disabled, visible: !!b?.getBoundingClientRect().width };
  });
  console.log('上传模式状态', JSON.stringify(st));
  if (!st.visible || st.disabled) throw new Error('上传表单未就绪');
  clickReceipt = await page.click('#btnSubmit1');
}
console.log('提交点击回执', JSON.stringify({ dialog: clickReceipt?.dialog || null, popups: clickReceipt?.popups || [] }));

for (let i = 0; i < 30; i++) {
  await sleep(1200);
  const s = await page.evaluate(() => ({
    url: location.href,
    layers: [...document.querySelectorAll('.layui-layer-content,.layui-layer-btn,.layui-layer-msg')].map((e) => e.innerText.trim()).filter(Boolean),
  }));
  if (!s.url.includes('/post.aspx')) { console.log('跳转到', s.url); break; }
  if (i === 29) throw new Error('提交后未跳转，页面提示：' + JSON.stringify(s.layers));
}
const afterSubmit = await page.url();
if (!afterSubmit.includes('payment.aspx') && !afterSubmit.includes('list.aspx')) {
  throw new Error('提交后进入未知页面：' + afterSubmit);
}

// ---------- 2. 结算页只保留 0 元免费项 ----------
if (afterSubmit.includes('payment.aspx')) {
  const initialTotal = await page.evaluate(() => document.querySelector('#sum_money')?.textContent.trim());
  console.log('结算初始总费用（页面默认勾选）', initialTotal);
  let reduceOn = await page.evaluate(() => document.querySelector('#aigc_reduce_double')?.classList.contains('new-middleon'));
  if (reduceOn) { await page.click('#aigc_reduce_double'); await sleep(900); }
  let addonsOn = await page.evaluate(() => document.querySelector('.supreme-addon-select-all')?.className.includes('has-selection'));
  if (addonsOn) { await page.click('.supreme-addon-select-all'); await sleep(1200); }
  let total = await page.evaluate(() => document.querySelector('#sum_money')?.textContent.trim());
  if (total !== '0.00') {
    const aigcOn = await page.evaluate(() => document.querySelector('.supreme-aigc-toggle')?.checked);
    if (aigcOn) {
      try { await page.click('.aigc-check-box'); } catch { await page.evaluate(() => document.querySelector('.supreme-aigc-toggle')?.click()); }
      await sleep(1200);
      total = await page.evaluate(() => document.querySelector('#sum_money')?.textContent.trim());
    }
  }
  const state = await page.evaluate(() => ({
    total: document.querySelector('#sum_money')?.textContent.trim(),
    selected: [...document.querySelectorAll('.new-middleon')].filter((e) => e.getBoundingClientRect().width > 0).map((e) => e.id || e.className.slice(0, 40)),
  }));
  console.log('取消付费项后', JSON.stringify(state));
  if (state.total !== '0.00') {
    throw new Error('结算总额不是 0.00（可能额度用尽/收费项变化），已停止，未点击支付。请在当前页面人工检查。');
  }
  await page.click('.submitPay');
  console.log('已点击结算（0 元免费）');
}

// ---------- 3. 等报告列表完成 ----------
for (let i = 0; i < 30; i++) {
  await sleep(1000);
  if ((await page.url()).includes('list.aspx')) break;
  if (i === 29) throw new Error('未回到报告列表页：' + (await page.url()));
}
const timeoutMs = Math.max(30, cfg.timeoutSeconds || 300) * 1000;
const started = Date.now();
let finalRow = null;
let lastRows = [];
while (Date.now() - started < timeoutMs) {
  const rows = await page.evaluate(() => [...document.querySelectorAll('tr')].map((tr) => tr.innerText.replace(/\s+/g, ' ').trim()).filter(Boolean));
  lastRows = rows;
  const hit = rows.find((r) => r.includes(cfg.title) && r.includes('至尊版'));
  if (hit && (hit.includes('已完成') || hit.includes('失败'))) { finalRow = hit; break; }
  await sleep(5000);
}
if (!finalRow || !finalRow.includes('已完成')) {
  console.error('未在等待时间内拿到已完成结果。最后相关行：', lastRows.filter((r) => r.includes(cfg.title)));
  throw new Error('检测未完成或失败');
}
const m = finalRow.match(/重复率\s*([0-9]+(?:\.[0-9]+)?)\s*%/);
const result = {
  checkedAt: new Date().toISOString(),
  mode: cfg.mode,
  title: cfg.title,
  ratePercent: m ? Number(m[1]) : null,
  row: finalRow,
  listUrl: await page.url(),
  notice: '结果来自报告列表行；检测字数/重复字数/重复处数请打开报告页复核。',
};
fs.writeFileSync(RESULT_URL, JSON.stringify(result, null, 2), 'utf8');
console.log('DONE', JSON.stringify(result));
await finishTask();
