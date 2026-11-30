#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
携号转网查询 —— 一键推送执行记录到「网格AI助手工作台」

设计目的：不再让模型手工拼 30 个字段的 JSON。直接读本轮已生成的通报文件，
自动解析出查询日期 / 生成时间 / 原始记录 / 去重号码 / 已出行号码 / 剔除后合计 /
网格分布，然后推送到工作台。

最小用法（技能第十一步就用这一条）：
    python "C:\\Users\\Administrator\\Desktop\\网格AI助手工作台\\push_from_report.py"

常用可选参数：
    --message-file <path>   通报文件，默认 D:\\携转查询\\grid_message.txt
    --started-at "YYYY-MM-DD HH:MM:SS"   任务开始时间（用于算运行时长，可选）
    --finished-at "YYYY-MM-DD HH:MM:SS"  任务结束时间，默认取通报里的生成时间
    --raw 92 --unique 37 --carried 25    数字对不上时手动覆盖
    --webhook-json <path>   网格 webhook 结果文件（webhook_push_result_*.json），可选
    --port-out-file <path>  已携出号码明细文本（每行一个号码），可选
    --notes "..."           追加备注
    --dry-run               只解析并打印，不推送

输出：
    [OK] 已推送记录（携号转网查询），模式=api|file ...
"""

import io
import json
import os
import re
import sys
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_MESSAGE_FILE = r"D:\携转查询\grid_message.txt"


def load_push_module():
    """复用同目录 push_record.py 的归一化与推送逻辑"""
    sys.path.insert(0, BASE_DIR)
    import push_record  # noqa: E402

    return push_record


def parse_args(argv):
    opts = {"message_file": DEFAULT_MESSAGE_FILE, "dry_run": False}
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--dry-run":
            opts["dry_run"] = True
            i += 1
            continue
        if a.startswith("--"):
            key = a[2:].replace("-", "_")
            if i + 1 >= len(argv):
                raise SystemExit(f"参数 {a} 缺少取值")
            opts[key] = argv[i + 1]
            i += 2
            continue
        i += 1
    return opts


def read_text(path):
    for enc in ("utf-8-sig", "utf-8", "gbk"):
        try:
            with io.open(path, encoding=enc) as f:
                return f.read()
        except UnicodeDecodeError:
            continue
    raise SystemExit(f"无法读取文件编码：{path}")


def grab(text, pattern, default=""):
    m = re.search(pattern, text)
    return m.group(1).strip() if m else default


def to_int(text, pattern, default=0):
    v = grab(text, pattern)
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def parse_grid_message(text):
    if "携号转网预警" not in text:
        raise SystemExit("通报文件内容不符合携转预警格式，请用 --message-file 指定正确文件")

    query_date = grab(text, r"查询日期[：:]\s*(\d{4}-\d{2}-\d{2})")
    generate_time = grab(text, r"生成时间[：:]\s*(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})")
    if not query_date or not generate_time:
        raise SystemExit("通报文件缺少「查询日期」或「生成时间」，无法自动解析")

    grids = []
    lines = text.splitlines()
    for idx, line in enumerate(lines):
        m = re.match(r"^\s*(\S+?网格)[：:]\s*(\d+)个\s*$", line)
        if not m:
            continue
        numbers = []
        if idx + 1 < len(lines):
            nm = re.search(r"号码[：:]\s*(.+)$", lines[idx + 1])
            if nm:
                for token in re.split(r"[、,，]", nm.group(1)):
                    token = token.strip()
                    if re.fullmatch(r"\d{5,}", token):
                        numbers.append(token)
        grids.append({"name": m.group(1).strip(), "numbers": numbers})

    return {
        "city": grab(text, r"查询地市[：:]\s*(\S+)", "龙岩"),
        "queryDate": query_date,
        "generateTime": generate_time,
        "rawRecords": to_int(text, r"原始记录[：:]\s*(\d+)"),
        "uniqueNumbers": to_int(text, r"去重号码[：:]\s*(\d+)"),
        "carriedOutCount": to_int(text, r"已出行号码[：:]\s*(\d+)"),
        "finalTotal": to_int(text, r"剔除后合计(\d+)个"),
        "grids": grids,
    }


def to_iso(local_time):
    return local_time.replace(" ", "T") + "+08:00"


def load_webhook(path):
    if not path or not os.path.exists(path):
        return False, []
    with io.open(path, encoding="utf-8-sig") as f:
        data = json.load(f)
    results = []
    for r in data.get("results", []):
        grid = r.get("grid") or r.get("name") or ""
        ok = r.get("status") == "success" or r.get("ok") is True
        results.append({"grid": grid, "ok": ok})
    return bool(results), results


def load_port_out(path):
    if not path or not os.path.exists(path):
        return []
    out = []
    for line in read_text(path).splitlines():
        v = line.strip()
        if re.fullmatch(r"\d{5,}", v):
            out.append(v)
    return out


def main():
    sys.stdout.reconfigure(encoding="utf-8") if hasattr(sys.stdout, "reconfigure") else None
    opts = parse_args(sys.argv[1:])

    message_file = opts["message_file"]
    if not os.path.exists(message_file):
        raise SystemExit(f"通报文件不存在：{message_file}")

    parsed = parse_grid_message(read_text(message_file))
    final_count = parsed["finalTotal"] or sum(len(g["numbers"]) for g in parsed["grids"])

    started = opts.get("started_at") or parsed["generateTime"]
    finished = opts.get("finished_at") or parsed["generateTime"]

    webhook_sent, webhook_results = load_webhook(opts.get("webhook_json"))
    carried_out_numbers = load_port_out(opts.get("port_out_file"))

    record = {
        "skillId": "nip_inout_list",
        "skillName": "携号转网查询",
        "startedAt": to_iso(started),
        "finishedAt": to_iso(finished),
        "queryDate": parsed["queryDate"],
        "city": parsed["city"],
        "rawRecords": int(opts.get("raw") or parsed["rawRecords"]),
        "uniqueNumbers": int(opts.get("unique") or parsed["uniqueNumbers"]),
        "carriedOutCount": int(opts.get("carried") or parsed["carriedOutCount"]),
        "finalCount": final_count,
        "grids": parsed["grids"],
        "carriedOutNumbers": carried_out_numbers,
        "unmatchedNumbers": [],
        "webhookSent": webhook_sent,
        "webhookResults": webhook_results,
        "notes": opts.get("notes", ""),
        "parsedFrom": os.path.basename(message_file),
    }

    total_numbers = sum(len(g.get("numbers", [])) for g in record["grids"])
    print(f"[解析] 通报文件：{message_file}")
    print(
        f"[解析] 查询日期 {record['queryDate']} / 生成时间 {parsed['generateTime']} / "
        f"原始 {record['rawRecords']} / 去重 {record['uniqueNumbers']} / "
        f"已出行 {record['carriedOutCount']} / 通报 {record['finalCount']} / "
        f"网格 {len(record['grids'])} 个（号码合计 {total_numbers}）"
    )
    if record["finalCount"] != total_numbers:
        print(
            f"[警告] 剔除后合计 {record['finalCount']} 与网格号码合计 {total_numbers} 不一致，"
            "请人工核对通报内容",
            file=sys.stderr,
        )

    if opts["dry_run"]:
        print(json.dumps(record, ensure_ascii=False, indent=2))
        print("[dry-run] 未推送")
        return

    push_record = load_push_module()
    rec = push_record.normalize(record)
    try:
        res = push_record.push_via_api(rec)
        mode = "api"
    except Exception:
        res = push_record.push_via_file(rec)
        mode = "file"

    print(f"[OK] 已推送记录（携号转网查询），模式={mode}，总计 {res.get('total', '?')} 条")


if __name__ == "__main__":
    main()