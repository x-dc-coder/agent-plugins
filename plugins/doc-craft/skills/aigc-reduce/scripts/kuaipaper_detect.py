#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
kuaipaper_detect.py — kuaipaper(SpeedAI) AIGC 检测接口客户端

逆向来源：https://kuaipaper.com/assets/index-*.js 里的 openapi 客户端

两种模式：

A) 文件检测（免费额度每日 5 次，返回全文字数分档统计，是本项目唯一可用的真值）
   POST /v1/ai_detect_report   multipart: file, FileName, username, title, author, [detect_type]
        → {"status":"processing","user_doc_id":"<uuid>"}
   POST /v1/docx/status       {"user_doc_id": ...}
        → {"status":"completed","progress":100,
           "result":"count:30806|ai_risk:32.30%|high:1596|medium:2460|low:5894|no:20856"}

   注意 ai_risk = (high+medium+low)/count，三档全部计入。
   high/medium/low 的百分比 = 该档字数 / count。

B) 段落检测（消耗通用点数约 10~15 点/次，余额不足返回 code=404 且 diff=差额）
   POST /v1/ai_detect_paragraphs
        {"text","username","keep_empty","detect_type"}
        → {"paragraphs":[{"index","text","ai_rate","ai_rate_percent","risk_level"}]}

用法：
    set KUAIPAPER_TOKEN=<浏览器 localStorage.token>
    set KUAIPAPER_USER=<浏览器 localStorage.username，如 wx_6g0aqgvv>

    python kuaipaper_detect.py --file 论文.docx
    python kuaipaper_detect.py --file 论文.docx --json out.json
    python kuaipaper_detect.py --text "一段文字"
    python kuaipaper_detect.py --doc-id <uuid>          # 复用已有 doc_id 直接查结果
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sys
import time
import urllib.error
import urllib.request
import uuid

BASE = "https://api.kuaipaper.com"

HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Origin": "https://kuaipaper.com",
    "Referer": "https://kuaipaper.com/",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
}


def _auth(token: str) -> dict:
    h = dict(HEADERS)
    h["Authorization"] = token if token.lower().startswith("bearer ") else f"Bearer {token}"
    return h


def _call(path: str, token: str, data: bytes | None = None,
          ctype: str = "application/json", timeout: int = 180) -> dict:
    headers = _auth(token)
    headers["Content-Type"] = ctype
    req = urllib.request.Request(BASE + path, data=data, headers=headers,
                                method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        raise RuntimeError(f"HTTP {e.code}: {body[:400]}") from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"网络错误: {e.reason}") from None
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        raise RuntimeError(f"非 JSON 响应: {body[:400]}") from None


# ---------------------------------------------------------------- A 文件检测


def _multipart(fields: dict, file_field: str, file_path: str) -> tuple[bytes, str]:
    """构造 multipart/form-data。字段顺序须与前端一致：file, FileName, username, title, author。"""
    boundary = "----dsh" + uuid.uuid4().hex
    out = bytearray()
    name = os.path.basename(file_path)
    ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"

    def add_text(k: str, v: str) -> None:
        out.extend(f"--{boundary}\r\n".encode())
        out.extend(f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode())
        out.extend(str(v).encode("utf-8"))
        out.extend(b"\r\n")

    with open(file_path, "rb") as f:
        blob = f.read()

    out.extend(f"--{boundary}\r\n".encode())
    out.extend(
        f'Content-Disposition: form-data; name="{file_field}"; filename="{name}"\r\n'.encode()
    )
    out.extend(f"Content-Type: {ctype}\r\n\r\n".encode())
    out.extend(blob)
    out.extend(b"\r\n")
    for k, v in fields.items():
        add_text(k, v)
    out.extend(f"--{boundary}--\r\n".encode())
    return bytes(out), f"multipart/form-data; boundary={boundary}"


def detect_file(token: str, path: str, username: str,
                title: str | None = None, author: str = "1",
                detect_type: str | None = None,
                timeout: int = 180, poll: int = 3, max_wait: int = 900) -> dict:
    name = os.path.basename(path)
    fields = {
        "FileName": name,
        "username": username,
        "title": title or os.path.splitext(name)[0][:20],
        "author": author,
    }
    if detect_type:
        fields["detect_type"] = detect_type
    payload, ctype = _multipart(fields, "file", path)

    first = _call("/v1/ai_detect_report", token, payload, ctype, timeout)
    doc_id = first.get("user_doc_id")
    if not doc_id:
        raise RuntimeError(f"未拿到 user_doc_id: {json.dumps(first, ensure_ascii=False)[:400]}")

    started = time.time()
    last = {}
    while time.time() - started < max_wait:
        st = _call("/v1/docx/status", token,
                   json.dumps({"user_doc_id": doc_id}).encode("utf-8"), "application/json", 60)
        last = st
        if st.get("status") == "completed":
            return {"doc_id": doc_id, "raw": st, **parse_result(st.get("result", ""))}
        if st.get("status") in ("error", "failed"):
            raise RuntimeError(f"检测失败: {json.dumps(st, ensure_ascii=False)[:400]}")
        time.sleep(poll)
    raise RuntimeError(f"超时未完成，最后状态: {json.dumps(last, ensure_ascii=False)[:300]} doc_id={doc_id}")


def parse_result(result: str) -> dict:
    """把 'count:30806|ai_risk:32.30%|high:1596|...' 解析成结构化字典。"""
    out: dict = {}
    for part in result.split("|"):
        if ":" not in part:
            continue
        k, v = part.split(":", 1)
        k, v = k.strip(), v.strip()
        if k == "count":
            out["count"] = int(float(v))
        elif k == "ai_risk":
            out["ai_risk"] = float(v.rstrip("%"))
        else:
            try:
                out[k] = int(float(v))
            except ValueError:
                out[k] = v
    c = out.get("count") or 0
    if c:
        for tier in ("high", "medium", "low", "no"):
            if tier in out:
                out[tier + "_pct"] = round(out[tier] / c * 100, 2)
    return out


# ---------------------------------------------------------------- B 段落检测


def _to_pct(rate=None, pct=None) -> float:
    if isinstance(pct, str):
        try:
            return float(pct.strip().rstrip("%"))
        except ValueError:
            pct = None
    if pct is not None:
        v = float(pct)
        return v * 100 if v <= 1.0 else v
    if rate is not None:
        v = float(rate)
        return v * 100 if v <= 1.0 else v
    return 0.0


def detect_paragraphs(token: str, text: str, username: str,
                      detect_type: str = "default", timeout: int = 180) -> dict:
    payload = json.dumps({
        "text": text, "username": username,
        "keep_empty": True, "detect_type": detect_type,
    }, ensure_ascii=False).encode("utf-8")
    obj = _call("/v1/ai_detect_paragraphs", token, payload, "application/json", timeout)
    code = obj.get("code")
    if code == 404:
        diff = obj.get("diff")
        raise RuntimeError(
            f"段落检测不可用（code=404）：通用点数不足，还需 {diff} 点。"
            f"改用 --file 走文件检测（每日免费 5 次）。"
        )
    if code not in (0, 200, None):
        raise RuntimeError(f"接口返回 code={code}: {obj.get('message') or obj}")
    return obj


def render_paragraphs(obj: dict) -> None:
    paras = obj.get("paragraphs") or []
    if not paras:
        print(json.dumps(obj, ensure_ascii=False, indent=2)[:1500])
        return
    print("=" * 84)
    print(f"{'#':>4}  {'字数':>6}  {'AI率':>8}  {'风险':>6}  文本")
    print("=" * 84)
    total = weighted = high_chars = 0
    rows = []
    for p in paras:
        text = (p.get("text") or "").strip()
        pct = _to_pct(p.get("ai_rate"), p.get("ai_rate_percent"))
        n = len(text.replace(" ", "").replace("\n", ""))
        total += n
        weighted += pct * n
        if pct >= 50:
            high_chars += n
        rows.append((p.get("index", "-"), n, pct, p.get("risk_level", ""), text))
        print(f"{str(p.get('index','-')):>4}  {n:>6}  {pct:>7.1f}%  "
              f"{str(p.get('risk_level','')):>6}  {text[:34]}")
    print("-" * 84)
    if total:
        print(f"总字数 {total}  加权 AI 率 {weighted/total:.1f}%  "
              f"AI率≥50% 字数 {high_chars} ({high_chars/total*100:.1f}%)")


# ---------------------------------------------------------------- CLI


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="kuaipaper AIGC 检测客户端（文件 / 段落）")
    ap.add_argument("--file", help="docx 路径，走文件检测（免费额度每日 5 次）")
    ap.add_argument("--text", help="直接贴一段，走段落检测（消耗点数）")
    ap.add_argument("--doc-id", help="已有 user_doc_id，直接查状态")
    ap.add_argument("--title", help="标题，默认取文件名")
    ap.add_argument("--author", default="1", help="作者，默认 1")
    ap.add_argument("--type", default=None, help="detect_type：zhiwang/weipu/turnitin 等，默认站点默认")
    ap.add_argument("--token", default=os.environ.get("KUAIPAPER_TOKEN", ""))
    ap.add_argument("--user", default=os.environ.get("KUAIPAPER_USER", ""))
    ap.add_argument("--json", help="结果写入 json")
    ap.add_argument("--poll", type=int, default=3)
    ap.add_argument("--max-wait", type=int, default=900)
    args = ap.parse_args(argv)

    if not args.token:
        print("缺少 token。登录 kuaipaper.com 后从 localStorage 取 token：\n"
              "  $env:KUAIPAPER_TOKEN='...'\n  $env:KUAIPAPER_USER='wx_xxx'", file=sys.stderr)
        return 2
    if not args.user:
        print("缺少 username（localStorage.username）", file=sys.stderr)
        return 2

    try:
        if args.doc_id:
            st = _call("/v1/docx/status", args.token,
                       json.dumps({"user_doc_id": args.doc_id}).encode("utf-8"))
            out = {"doc_id": args.doc_id, "raw": st, **parse_result(st.get("result", ""))}
        elif args.file:
            print(f"提交文件检测：{args.file}")
            out = detect_file(args.token, args.file, args.user, args.title, args.author,
                              args.type, poll=args.poll, max_wait=args.max_wait)
        elif args.text:
            print(f"提交段落检测：{len(args.text)} 字符")
            obj = detect_paragraphs(args.token, args.text, args.user, args.type or "default")
            if args.json:
                with open(args.json, "w", encoding="utf-8") as f:
                    json.dump(obj, f, ensure_ascii=False, indent=2)
                print(f"原始响应 → {args.json}\n")
            render_paragraphs(obj)
            return 0
        else:
            print("需要 --file / --text / --doc-id 之一", file=sys.stderr)
            return 2
    except RuntimeError as e:
        print(f"失败: {e}", file=sys.stderr)
        return 1

    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
        print(f"结果 → {args.json}\n")

    print("=" * 60)
    print(f"doc_id      {out['doc_id']}")
    print(f"总字数      {out.get('count')}")
    print(f"ai_risk     {out.get('ai_risk')}%   ← (high+medium+low)/count")
    for tier, label in (("high", "高度疑似"), ("medium", "中度疑似"),
                         ("low", "轻度疑似"), ("no", "无风险")):
        if tier in out:
            print(f"{label}    {out[tier]:>6} 字  {out.get(tier + '_pct')}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

