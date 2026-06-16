import hashlib
import json
import os
import re
import sqlite3
import time
from datetime import datetime, date, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse, FileResponse

APP_NAME = "csbaoyanclaw"

DB_PATH = Path(os.getenv("DB_PATH", "/data/csbaoyanclaw.db"))
REPORT_DIR = Path(os.getenv("REPORT_DIR", "/reports"))

TARGET_GROUP_ID = str(os.getenv("TARGET_GROUP_ID", "")).strip()
ADMIN_QQ = str(os.getenv("ADMIN_QQ", "")).strip()

HASH_SALT = os.getenv("HASH_SALT", "csbaoyanclaw")
TZ_NAME = os.getenv("TZ", "Asia/Shanghai")

AI_BASE_URL = os.getenv("AI_BASE_URL", "https://api.deepseek.com").rstrip("/")
AI_API_KEY = os.getenv("AI_API_KEY", "").strip()
AI_MODEL = os.getenv("AI_MODEL", "deepseek-v4-pro")

NAPCAT_API_URL = os.getenv("NAPCAT_API_URL", "http://napcat:3000").rstrip("/")
NAPCAT_ACCESS_TOKEN = os.getenv("NAPCAT_ACCESS_TOKEN", "").strip()

DAILY_REPORT_HOUR = int(os.getenv("DAILY_REPORT_HOUR", "23"))
DAILY_REPORT_MINUTE = int(os.getenv("DAILY_REPORT_MINUTE", "30"))
AUTO_PUSH_DAILY_REPORT = os.getenv("AUTO_PUSH_DAILY_REPORT", "true").lower() == "true"

MAX_MESSAGES_FOR_REPORT = int(os.getenv("MAX_MESSAGES_FOR_REPORT", "800"))
MAX_CHARS_FOR_LLM = int(os.getenv("MAX_CHARS_FOR_LLM", "24000"))

KEYWORDS = [
    "保研", "推免", "夏令营", "预推免", "九推", "报名", "截止", "ddl", "DDL",
    "材料", "成绩单", "排名证明", "推荐信", "个人陈述", "简历", "导师",
    "招生", "联系导师", "套磁", "机试", "面试", "复试", "入营", "优营",
    "offer", "候补", "系统", "官网", "通知", "计算机学院", "软件学院",
    "人工智能学院", "网安", "电子信息", "专硕", "学硕", "直博",
    "清华", "北大", "浙大", "上交", "复旦", "中科大", "南大", "哈工大",
    "北航", "北理", "东南", "西交", "华科", "武大", "中山", "同济",
    "南开", "天大", "成电", "西电", "国科大", "中科院", "西湖大学"
]

IGNORE_PATTERNS = [
    r"^\s*$",
    r"^[。？?！!哈啊嗯哦额]+$",
    r"^(谢谢|蹲|同问|mark|cy|插眼|dd|顶|好|牛|强|nb|6|1)\s*$",
]

app = FastAPI(title="csbaoyanclaw")
STATIC_DIR = Path("/app/static")


def now_ts() -> int:
    return int(time.time())


def today_str() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def day_range(day: str) -> tuple[int, int]:
    dt = datetime.strptime(day, "%Y-%m-%d")
    start = int(dt.timestamp())
    end = int((dt + timedelta(days=1)).timestamp())
    return start, end


def anonymize(value: Any) -> str:
    if value is None:
        return ""
    text = f"{HASH_SALT}:{value}"
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def safe_json_loads(text: str, default: Any) -> Any:
    try:
        return json.loads(text)
    except Exception:
        return default


def extract_json_block(text: str) -> Any:
    text = text.strip()
    try:
        return json.loads(text)
    except Exception:
        pass

    m = re.search(r"```json\s*(.*?)\s*```", text, re.S)
    if m:
        return safe_json_loads(m.group(1), None)

    m = re.search(r"(\{.*\}|\[.*\])", text, re.S)
    if m:
        return safe_json_loads(m.group(1), None)

    return None


def message_to_text(message: Any) -> str:
    if message is None:
        return ""

    if isinstance(message, str):
        return message.strip()

    if isinstance(message, list):
        parts = []
        for seg in message:
            if not isinstance(seg, dict):
                continue
            seg_type = seg.get("type", "")
            data = seg.get("data") or {}

            if seg_type == "text":
                parts.append(str(data.get("text", "")))
            elif seg_type == "image":
                parts.append("[图片]")
            elif seg_type == "face":
                parts.append("[表情]")
            elif seg_type == "at":
                parts.append(f"@{data.get('qq', '')}")
            elif seg_type == "reply":
                parts.append("[回复消息]")
            elif seg_type == "file":
                parts.append(f"[文件]{data.get('name', '')}")
            elif seg_type == "json":
                parts.append("[JSON卡片]")
            elif seg_type == "xml":
                parts.append("[XML卡片]")
            else:
                parts.append(f"[{seg_type}]")

        return " ".join(p for p in parts if p).strip()

    return str(message)



def clean_message_text(text: Any) -> str:
    """清理 NapCat/OneBot CQ 码，让日报和问答更适合阅读。"""
    if text is None:
        return ""

    text = str(text)

    def repl(match):
        cq_type = match.group(1)
        body = match.group(0)

        if cq_type == "image":
            return "[图片]"
        if cq_type == "face":
            return "[表情]"
        if cq_type == "reply":
            return "[回复消息]"
        if cq_type == "at":
            m = re.search(r"qq=([^,\]]+)", body)
            return f"[@{m.group(1)}]" if m else "[@用户]"
        if cq_type == "file":
            m = re.search(r"name=([^,\]]+)", body)
            return f"[文件:{m.group(1)}]" if m else "[文件]"
        if cq_type == "json":
            return "[JSON卡片]"
        if cq_type == "xml":
            return "[XML卡片]"
        if cq_type == "video":
            return "[视频]"
        if cq_type == "record":
            return "[语音]"
        return f"[{cq_type}]"

    text = re.sub(r"\[CQ:([A-Za-z0-9_]+)(?:,[^\]]*)?\]", repl, text)
    text = text.replace("&amp;", "&")
    text = text.replace("&#91;", "[")
    text = text.replace("&#93;", "]")
    text = re.sub(r"\s+", " ", text).strip()
    return text


def is_probably_useful(text: str) -> bool:
    if not text:
        return False
    for pat in IGNORE_PATTERNS:
        if re.match(pat, text, re.I):
            return False
    return any(k in text for k in KEYWORDS) or bool(re.search(r"https?://", text))


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)

    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("""
        CREATE TABLE IF NOT EXISTS raw_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_key TEXT UNIQUE,
            event_time INTEGER,
            post_type TEXT,
            message_type TEXT,
            group_id TEXT,
            sender_hash TEXT,
            message_id TEXT,
            raw_message TEXT,
            is_candidate INTEGER DEFAULT 0,
            payload_json TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """)

        conn.execute("""
        CREATE TABLE IF NOT EXISTS extracted_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            report_date TEXT,
            category TEXT,
            title TEXT,
            school TEXT,
            college TEXT,
            stage TEXT,
            deadline TEXT,
            credibility TEXT,
            summary TEXT,
            action_suggestion TEXT,
            source_message_ids TEXT,
            item_json TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """)

        conn.execute("""
        CREATE TABLE IF NOT EXISTS reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            report_date TEXT UNIQUE,
            plain_text TEXT,
            markdown TEXT,
            message_count INTEGER,
            candidate_count INTEGER,
            pushed INTEGER DEFAULT 0,
            report_path TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """)

        conn.execute("CREATE INDEX IF NOT EXISTS idx_raw_group_time ON raw_messages(group_id, event_time)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_raw_candidate ON raw_messages(is_candidate)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_items_date ON extracted_items(report_date)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_reports_date ON reports(report_date)")


def db_execute(sql: str, params: tuple = ()) -> None:
    init_db()
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(sql, params)


def db_query(sql: str, params: tuple = ()) -> List[sqlite3.Row]:
    init_db()
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute(sql, params).fetchall()



async def call_llm(messages: List[Dict[str, str]], temperature: float = 0.2, max_tokens: int = 4096) -> str:
    if not AI_API_KEY:
        raise RuntimeError("AI_API_KEY is empty")

    url = f"{AI_BASE_URL}/chat/completions"
    headers = {
        "Authorization": f"Bearer {AI_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": AI_MODEL,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }

    async with httpx.AsyncClient(timeout=180) as client:
        resp = await client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()

        choice = data["choices"][0]
        msg = choice.get("message") or {}
        content = msg.get("content") or ""
        reasoning_content = msg.get("reasoning_content") or ""
        finish_reason = choice.get("finish_reason")

        if not content.strip():
            raise RuntimeError(
                f"LLM returned empty content; finish_reason={finish_reason}; "
                f"reasoning_len={len(reasoning_content)}"
            )

        return content



def load_day_messages(day: str) -> List[sqlite3.Row]:
    """
    读取指定日期的全部目标群消息。

    注意：
    - 这里不再 LIMIT 800。
    - 因为日报的 AI 输入已经在 select_report_rows() 中做了高分候选筛选。
    - message_count 应该表示当天真实入库消息数，而不是参与 LLM 的消息数。
    """
    start_ts, end_ts = day_range(day)
    return db_query(
        """
        SELECT id, event_time, sender_hash, raw_message, is_candidate
        FROM raw_messages
        WHERE group_id = ? AND event_time >= ? AND event_time < ?
        ORDER BY event_time ASC, id ASC
        """,
        (TARGET_GROUP_ID, start_ts, end_ts),
    )


# 日报提取质量控制参数
MIN_CANDIDATE_SCORE = int(os.getenv("MIN_CANDIDATE_SCORE", "4"))
MAX_CANDIDATES_FOR_LLM = int(os.getenv("MAX_CANDIDATES_FOR_LLM", "120"))
CONTEXT_WINDOW = int(os.getenv("CONTEXT_WINDOW", "1"))

LAST_REPORT_DEBUG: Dict[str, Any] = {}


def score_message_quality(text: Any, is_candidate: int = 0) -> int:
    """给消息打分，用于决定是否送入日报抽取模型。"""
    text = clean_message_text(text)
    if not text:
        return -10

    score = 0

    # 明显噪声
    if len(text) <= 2:
        score -= 4
    if re.fullmatch(r"(\[图片\]|\[表情\]|\[回复消息\]|\[@[^\]]+\]|\s)+", text):
        score -= 6
    for pat in IGNORE_PATTERNS:
        if re.match(pat, text, re.I):
            score -= 6

    # 强信号：官方通知、申请阶段、DDL
    strong_terms = [
        "夏令营", "预推免", "九推", "推免", "报名", "截止", "ddl", "DDL",
        "入营", "优营", "复试", "机试", "面试", "offer", "候补",
        "招生简章", "通知", "系统开放", "系统关闭"
    ]
    for term in strong_terms:
        if term in text:
            score += 5

    # 材料信号
    material_terms = [
        "材料", "成绩单", "排名证明", "推荐信", "个人陈述", "简历",
        "获奖证明", "英语成绩", "四六级", "身份证", "学生证"
    ]
    for term in material_terms:
        if term in text:
            score += 4

    # 导师/套磁信号
    tutor_terms = ["导师", "联系导师", "套磁", "陶瓷", "课题组", "推荐入营", "老师推荐"]
    for term in tutor_terms:
        if term in text:
            score += 3

    # 学校/院所信号
    school_terms = [
        "清华", "北大", "浙大", "上交", "复旦", "中科大", "中国科学技术大学",
        "南大", "南京大学", "哈工大", "北航", "北理", "东南", "西交",
        "华科", "武大", "中山", "同济", "南开", "天大", "成电", "西电",
        "国科大", "中科院", "软件所", "信工所", "深先院", "上高院",
        "西湖大学", "计自软", "清软", "叉院"
    ]
    for term in school_terms:
        if term in text:
            score += 3

    # 链接、日期、时间
    if re.search(r"https?://", text):
        score += 8
    if re.search(r"\d{1,2}[./月-]\d{1,2}", text) or re.search(r"\d{4}-\d{1,2}-\d{1,2}", text):
        score += 3
    if re.search(r"(今天|明天|后天|本周|下周|今晚|月底|月初|截止前)", text):
        score += 2

    # 问句也可能有价值，例如“中科大夏令营只能报一个？”
    if "?" in text or "？" in text or "吗" in text:
        score += 1

    # 旧候选标记仍然保留一点权重
    if is_candidate:
        score += 1

    return score


def select_report_rows(rows: List[sqlite3.Row], max_candidates: Optional[int] = None) -> tuple[List[sqlite3.Row], Dict[str, Any]]:
    """从全天消息中选择高价值候选，并补充前后上下文。"""
    max_candidates = max_candidates or MAX_CANDIDATES_FOR_LLM

    scored = []
    for idx, r in enumerate(rows):
        text = clean_message_text(r["raw_message"])
        score = score_message_quality(text, r["is_candidate"])

        if score >= MIN_CANDIDATE_SCORE:
            scored.append((score, idx, r))

    score_candidate_count = len(scored)

    # 先按分数降序，再按时间靠后优先
    top = sorted(
        scored,
        key=lambda x: (x[0], int(x[2]["event_time"]), int(x[2]["id"])),
        reverse=True
    )[:max_candidates]

    selected_indices = set()
    selected_ids = []

    for score, idx, r in top:
        selected_ids.append(int(r["id"]))

        left = max(0, idx - CONTEXT_WINDOW)
        right = min(len(rows), idx + CONTEXT_WINDOW + 1)
        for j in range(left, right):
            selected_indices.add(j)

    selected_rows = [rows[i] for i in sorted(selected_indices)]

    debug = {
        "score_candidate_count": score_candidate_count,
        "selected_count": len(selected_rows),
        "selected_core_count": len(top),
        "selected_message_ids": selected_ids,
        "min_candidate_score": MIN_CANDIDATE_SCORE,
        "max_candidates_for_llm": max_candidates,
        "context_window": CONTEXT_WINDOW,
    }

    return selected_rows, debug


def build_message_block(rows: List[sqlite3.Row], candidates_only: bool = False) -> str:
    lines = []

    for r in rows:
        text = clean_message_text(str(r["raw_message"]).replace("\n", " "))
        if not text:
            continue

        score = score_message_quality(text, r["is_candidate"])
        tag = "候选" if score >= MIN_CANDIDATE_SCORE else "上下文"
        t = datetime.fromtimestamp(int(r["event_time"])).strftime("%H:%M:%S")

        lines.append(
            f"[msg_id={r['id']}][{t}][score={score}][{tag}][user={r['sender_hash']}] {text}"
        )

    block = "\n".join(lines)

    # 不再简单保留最后一段，而是从前向后截断，避免只保留后半段闲聊
    if len(block) > MAX_CHARS_FOR_LLM:
        block = block[:MAX_CHARS_FOR_LLM]

    return block


async def extract_items_with_llm(day: str, rows: List[sqlite3.Row]) -> List[Dict[str, Any]]:
    global LAST_REPORT_DEBUG

    if not rows:
        LAST_REPORT_DEBUG = {
            "score_candidate_count": 0,
            "selected_count": 0,
            "selected_core_count": 0,
            "selected_message_ids": [],
        }
        return []

    last_error = None

    # 如果候选过多，失败后逐步缩小输入规模重试
    candidate_caps = [
        MAX_CANDIDATES_FOR_LLM,
        max(60, MAX_CANDIDATES_FOR_LLM // 2),
        30,
    ]

    for cap in candidate_caps:
        selected_rows, debug = select_report_rows(rows, max_candidates=cap)
        LAST_REPORT_DEBUG = debug

        if not selected_rows:
            return []

        block = build_message_block(selected_rows)

        if not block.strip():
            return []

        system = """你是 csbaoyanclaw 的保研情报分析模块。
你的任务是从 QQ 群消息中筛选计算机保研相关的高价值信息。
注意：
1. 群消息不一定正确，不能把传闻当事实。
2. 只提取与保研、夏令营、预推免、九推、导师招生、材料、机试面试经验、DDL 相关的信息。
3. 输入中 [候选] 是更可能有价值的消息，[上下文] 只用于理解前后语境。
4. 闲聊、情绪表达、重复附和、无明确内容的信息不要提取。
5. 必须标注可信度：
   A=有官网链接/官方通知/官方文件/明确官方截图；
   B=群友转发且有明确来源；
   C=群友经验分享；
   D=未经证实的传闻或待核验信息。
6. 输出必须是 JSON 数组，不要输出解释文字。"""

        user = f"""日期：{day}

请从下面消息中提取保研情报，输出 JSON 数组。每个元素字段：
category: official_notice / ddl / material / experience / tutor / resource / rumor / other
title: 简短标题
school: 学校名称，没有则 null
college: 学院名称，没有则 null
stage: 夏令营/预推免/九推/导师招生/经验分享/材料要求，没有则 null
deadline: 截止时间，没有则 null
credibility: A/B/C/D
summary: 2-4句摘要
action_suggestion: 给用户的下一步建议
source_message_ids: 引用的 msg_id 数组

统计信息：
- 原始消息数：{len(rows)}
- 本次送入模型消息数：{len(selected_rows)}
- 本次核心候选数：{debug.get("selected_core_count")}

群消息：
{block}
"""

        try:
            text = await call_llm(
                [{"role": "system", "content": system}, {"role": "user", "content": user}],
                temperature=0.1,
                max_tokens=8192,
            )

            data = extract_json_block(text)

            if isinstance(data, list):
                LAST_REPORT_DEBUG["llm_attempt_cap"] = cap
                LAST_REPORT_DEBUG["llm_error"] = None
                return data

            last_error = f"LLM output is not JSON array, preview={text[:300]}"

        except Exception as e:
            last_error = str(e)

    LAST_REPORT_DEBUG["llm_error"] = last_error
    return []


def fallback_items(day: str, rows: List[sqlite3.Row]) -> List[Dict[str, Any]]:
    items = []
    for r in rows:
        text = r["raw_message"]
        if not is_probably_useful(text):
            continue
        items.append({
            "category": "other",
            "title": text[:40],
            "school": None,
            "college": None,
            "stage": None,
            "deadline": None,
            "credibility": "D",
            "summary": text[:200],
            "action_suggestion": "该信息由关键词规则筛选，建议人工核验。",
            "source_message_ids": [r["id"]],
        })
    return items[:30]


def save_items(day: str, items: List[Dict[str, Any]]) -> None:
    db_execute("DELETE FROM extracted_items WHERE report_date = ?", (day,))
    with sqlite3.connect(DB_PATH) as conn:
        for item in items:
            conn.execute(
                """
                INSERT INTO extracted_items (
                    report_date, category, title, school, college, stage,
                    deadline, credibility, summary, action_suggestion,
                    source_message_ids, item_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    day,
                    item.get("category"),
                    item.get("title"),
                    item.get("school"),
                    item.get("college"),
                    item.get("stage"),
                    item.get("deadline"),
                    item.get("credibility"),
                    item.get("summary"),
                    item.get("action_suggestion"),
                    json.dumps(item.get("source_message_ids", []), ensure_ascii=False),
                    json.dumps(item, ensure_ascii=False),
                ),
            )



def category_label(value: Any) -> str:
    mapping = {
        "official_notice": "官方通知",
        "ddl": "截止时间",
        "material": "材料要求",
        "experience": "经验分享",
        "tutor": "导师招生",
        "resource": "资料资源",
        "rumor": "待核实传闻",
        "other": "其他信息",
        None: "其他信息",
        "": "其他信息",
    }
    return mapping.get(value, str(value))


def item_to_line(i: Dict[str, Any], idx: int) -> str:
    title = i.get("title") or "未命名信息"
    school = i.get("school") or "未明确学校"
    college = i.get("college") or "未明确学院"
    stage = i.get("stage") or i.get("category") or "未分类"
    deadline = i.get("deadline") or "未提及"
    credibility = i.get("credibility") or "D"
    summary = i.get("summary") or ""
    action = i.get("action_suggestion") or "建议进一步核验。"
    return (
        f"{idx}. 【{credibility}级】{title}\n"
        f"   学校/学院：{school} / {college}\n"
        f"   类型：{stage}\n"
        f"   截止时间：{deadline}\n"
        f"   摘要：{summary}\n"
        f"   建议：{action}"
    )



def build_plain_report(day: str, rows: List[sqlite3.Row], items: List[Dict[str, Any]]) -> str:
    total = len(rows)
    keyword_candidates = sum(1 for r in rows if r["is_candidate"])

    debug = LAST_REPORT_DEBUG or {}
    score_candidates = debug.get("score_candidate_count", 0)
    selected_count = debug.get("selected_count", 0)
    selected_core_count = debug.get("selected_core_count", 0)

    high = [i for i in items if i.get("credibility") in ("A", "B")]
    ddl = [i for i in items if i.get("category") == "ddl" or i.get("deadline")]
    exp = [i for i in items if i.get("category") == "experience"]
    rumor = [i for i in items if i.get("credibility") == "D" or i.get("category") == "rumor"]

    lines = [
        f"【保研群情报日报】{day}",
        "",
        "今日概况：",
        f"- 今日入库群消息总数：{total} 条",
        f"- 关键词候选：{keyword_candidates} 条",
        f"- 打分候选：{score_candidates} 条",
        f"- 核心候选：{selected_core_count} 条",
        f"- 送入 AI 上下文：{selected_count} 条",
        f"- 提取高价值信息：{len(items)} 条",
        f"- A/B 级较可信信息：{len(high)} 条",
        f"- 待核实/传闻：{len(rumor)} 条",
        "",
        "一、今日重要信息",
    ]

    if items:
        for idx, item in enumerate(items[:12], 1):
            lines.append(item_to_line(item, idx))
    else:
        lines.append("今日未提取到明显高价值保研信息。")

    lines.append("")
    lines.append("二、今日 DDL / 时间节点")
    if ddl:
        for idx, item in enumerate(ddl[:8], 1):
            lines.append(
                f"{idx}. {item.get('title')}；截止时间：{item.get('deadline') or '未提及'}；可信度：{item.get('credibility') or 'D'}级"
            )
    else:
        lines.append("未发现明确 DDL。")

    lines.append("")
    lines.append("三、经验与建议")
    if exp:
        for idx, item in enumerate(exp[:6], 1):
            lines.append(f"{idx}. {item.get('summary')}")
    else:
        lines.append("今日未发现明显经验贴。")

    lines.append("")
    lines.append("四、待核实信息")
    if rumor:
        for idx, item in enumerate(rumor[:6], 1):
            lines.append(f"{idx}. {item.get('title')}：{item.get('summary')}")
    else:
        lines.append("暂无明显待核实传闻。")

    lines.append("")
    lines.append("五、明日行动建议")
    lines.append("1. 优先核验 A/B 级通知中的官网链接和截止时间。")
    lines.append("2. 对含推荐信、排名证明、个人陈述的信息提前准备材料。")
    lines.append("3. C/D 级群友经验只作为线索，不直接作为投递依据。")

    return "\n".join(lines)


def build_markdown_report(day: str, rows: List[sqlite3.Row], items: List[Dict[str, Any]]) -> str:
    total = len(rows)
    keyword_candidates = sum(1 for r in rows if r["is_candidate"])

    debug = LAST_REPORT_DEBUG or {}
    score_candidates = debug.get("score_candidate_count", 0)
    selected_count = debug.get("selected_count", 0)
    selected_core_count = debug.get("selected_core_count", 0)
    selected_ids = set(debug.get("selected_message_ids", []))

    md = [
        f"# {day} 保研 QQ 群情报日报",
        "",
        "## 1. 今日概况",
        "",
        f"- 今日入库群消息总数：{total} 条",
        f"- 关键词候选：{keyword_candidates} 条",
        f"- 打分候选：{score_candidates} 条",
        f"- 核心候选：{selected_core_count} 条",
        f"- 送入 AI 上下文：{selected_count} 条",
        f"- 提取高价值信息：{len(items)} 条",
        "",
        "## 2. 今日重要信息",
        "",
    ]

    if not items:
        md.append("今日未提取到明显高价值保研信息。")
        md.append("")
    else:
        for idx, item in enumerate(items, 1):
            source_ids = item.get("source_message_ids", [])
            md.extend([
                f"### {idx}. {item.get('title') or '未命名信息'}",
                "",
                f"- 类别：{category_label(item.get('category'))}",
                f"- 学校：{item.get('school') or '未明确'}",
                f"- 学院：{item.get('college') or '未明确'}",
                f"- 阶段：{item.get('stage') or '未明确'}",
                f"- 截止时间：{item.get('deadline') or '未提及'}",
                f"- 可信度：{item.get('credibility') or 'D'}",
                f"- 摘要：{item.get('summary') or ''}",
                f"- 行动建议：{item.get('action_suggestion') or '建议人工核验。'}",
                f"- 来源消息 ID：{', '.join(map(str, source_ids))}",
                "",
            ])

    md.extend([
        "## 3. 可信度说明",
        "",
        "- A：有官网链接、官方通知、官方文件或明确官方截图。",
        "- B：群友转发且有明确来源。",
        "- C：群友经验分享，可参考但不代表官方要求。",
        "- D：未经证实的传闻或待核验线索。",
        "",
        "## 4. 原始消息索引",
        "",
    ])

    # 原始索引用于追溯，不全部塞给 AI；这里最多展示最近 120 条，避免 Markdown 过长
    recent_rows = rows[-120:]

    for r in recent_rows:
        t = datetime.fromtimestamp(int(r["event_time"])).strftime("%H:%M:%S")
        text = clean_message_text(str(r["raw_message"]).replace("\n", " "))
        if not text:
            continue

        mark = " ⭐" if int(r["id"]) in selected_ids else ""
        md.append(f"- `{r['id']}` `{t}` `{r['sender_hash']}`{mark} {text}")

    return "\n".join(md)


async def send_private_message(message: str) -> Dict[str, Any]:
    if not ADMIN_QQ:
        return {"ok": False, "reason": "ADMIN_QQ empty"}

    headers = {}
    params = {}
    if NAPCAT_ACCESS_TOKEN:
        headers["Authorization"] = f"Bearer {NAPCAT_ACCESS_TOKEN}"
        params["access_token"] = NAPCAT_ACCESS_TOKEN

    payload1 = {
        "user_id": int(ADMIN_QQ),
        "message": message,
    }
    payload2 = {
        "message_type": "private",
        "user_id": int(ADMIN_QQ),
        "message": message,
    }

    async with httpx.AsyncClient(timeout=30) as client:
        try:
            r = await client.post(f"{NAPCAT_API_URL}/send_private_msg", headers=headers, params=params, json=payload1)
            if r.status_code < 400:
                return {"ok": True, "api": "send_private_msg", "response": r.json()}
        except Exception as e:
            last_err = str(e)

        try:
            r = await client.post(f"{NAPCAT_API_URL}/send_msg", headers=headers, params=params, json=payload2)
            if r.status_code < 400:
                return {"ok": True, "api": "send_msg", "response": r.json()}
            return {"ok": False, "status": r.status_code, "text": r.text}
        except Exception as e:
            return {"ok": False, "error": str(e), "last_error": locals().get("last_err")}



async def generate_report(day: Optional[str] = None, push: bool = False) -> Dict[str, Any]:
    init_db()
    day = day or today_str()
    rows = load_day_messages(day)

    items: List[Dict[str, Any]] = []
    llm_error = None
    fallback_used = False

    if rows:
        try:
            items = await extract_items_with_llm(day, rows)
            llm_error = (LAST_REPORT_DEBUG or {}).get("llm_error")
        except Exception as e:
            llm_error = str(e)
            items = []

        # 如果模型没有提取到，但本地规则选出了候选，则用规则 fallback 生成 D 级待核验信息
        debug = LAST_REPORT_DEBUG or {}
        if not items and debug.get("selected_message_ids"):
            selected_ids = set(debug.get("selected_message_ids", []))
            selected_rows = [
                r for r in rows
                if int(r["id"]) in selected_ids and score_message_quality(r["raw_message"], r["is_candidate"]) >= MIN_CANDIDATE_SCORE
            ]
            items = fallback_items(day, selected_rows)
            fallback_used = True

    save_items(day, items)

    plain = build_plain_report(day, rows, items)
    md = build_markdown_report(day, rows, items)

    report_path = REPORT_DIR / f"{day}.md"
    report_path.write_text(md, encoding="utf-8")

    pushed = 0
    push_result = None
    if push:
        push_result = await send_private_message(plain[:3800])
        pushed = 1 if push_result.get("ok") else 0

    db_execute(
        """
        INSERT INTO reports(report_date, plain_text, markdown, message_count, candidate_count, pushed, report_path)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(report_date) DO UPDATE SET
            plain_text=excluded.plain_text,
            markdown=excluded.markdown,
            message_count=excluded.message_count,
            candidate_count=excluded.candidate_count,
            pushed=excluded.pushed,
            report_path=excluded.report_path,
            created_at=CURRENT_TIMESTAMP
        """,
        (
            day,
            plain,
            md,
            len(rows),
            sum(1 for r in rows if r["is_candidate"]),
            pushed,
            str(report_path),
        ),
    )

    debug = LAST_REPORT_DEBUG or {}

    return {
        "ok": True,
        "date": day,
        "message_count": len(rows),
        "keyword_candidate_count": sum(1 for r in rows if r["is_candidate"]),
        "score_candidate_count": debug.get("score_candidate_count", 0),
        "selected_count": debug.get("selected_count", 0),
        "selected_core_count": debug.get("selected_core_count", 0),
        "item_count": len(items),
        "fallback_used": fallback_used,
        "report_path": str(report_path),
        "pushed": bool(pushed),
        "push_result": push_result,
        "llm_error": llm_error,
    }


async def answer_question(question: str) -> Dict[str, Any]:
    init_db()

    q = question.strip()

    # 1. 从问题中提取可用于 LIKE 的关键词
    raw_keywords = re.findall(r"[\u4e00-\u9fa5A-Za-z0-9_\-]+", q)
    stopwords = {
        "今天", "群里", "提到", "提到了", "哪些", "什么", "信息", "保研",
        "一下", "总结", "有没有", "的", "了", "吗", "呢", "请问"
    }
    keywords = [w for w in raw_keywords if len(w) >= 2 and w not in stopwords]

    # 泛问题兜底关键词
    if not keywords:
        keywords = ["夏令营", "预推免", "九推", "导师", "推荐", "入营", "材料", "截止"]

    context_parts = []

    # 2. 关键词检索结构化情报
    item_rows = []
    for kw in keywords[:8]:
        like = f"%{kw}%"
        item_rows.extend(db_query(
            """
            SELECT report_date, title, school, college, deadline, credibility, summary, action_suggestion
            FROM extracted_items
            WHERE title LIKE ? OR school LIKE ? OR college LIKE ? OR summary LIKE ? OR action_suggestion LIKE ?
            ORDER BY report_date DESC, id DESC
            LIMIT 10
            """,
            (like, like, like, like, like),
        ))

    # 去重
    seen = set()
    unique_items = []
    for r in item_rows:
        key = (r["report_date"], r["title"], r["summary"])
        if key not in seen:
            seen.add(key)
            unique_items.append(r)

    if unique_items:
        context_parts.append("【结构化情报】")
        for r in unique_items[:30]:
            context_parts.append(
                f"- 日期:{r['report_date']} 标题:{r['title']} 学校:{r['school']} 学院:{r['college']} "
                f"截止:{r['deadline']} 可信度:{r['credibility']} 摘要:{r['summary']} 建议:{r['action_suggestion']}"
            )

    # 3. 关键词检索原始候选消息
    raw_rows = []
    for kw in keywords[:8]:
        like = f"%{kw}%"
        raw_rows.extend(db_query(
            """
            SELECT id, event_time, raw_message
            FROM raw_messages
            WHERE group_id=? AND raw_message LIKE ?
            ORDER BY event_time DESC
            LIMIT 10
            """,
            (TARGET_GROUP_ID, like),
        ))

    seen = set()
    unique_raws = []
    for r in raw_rows:
        key = r["id"]
        if key not in seen:
            seen.add(key)
            unique_raws.append(r)

    if unique_raws:
        context_parts.append("【原始群消息片段】")
        for r in unique_raws[:30]:
            t = datetime.fromtimestamp(int(r["event_time"])).strftime("%Y-%m-%d %H:%M:%S")
            context_parts.append(f"- msg_id={r['id']} 时间:{t} 内容:{clean_message_text(r['raw_message'])}")

    # 4. 关键兜底：无论关键词是否命中，都追加最近日报和最近结构化情报
    fallback_reports = db_query(
        """
        SELECT report_date, plain_text, report_path
        FROM reports
        ORDER BY report_date DESC
        LIMIT 5
        """
    )

    fallback_items = db_query(
        """
        SELECT report_date, title, school, college, deadline, credibility, summary, action_suggestion
        FROM extracted_items
        ORDER BY report_date DESC, id DESC
        LIMIT 30
        """
    )

    if fallback_items:
        context_parts.append("【最近结构化情报】")
        for r in fallback_items:
            context_parts.append(
                f"- 日期:{r['report_date']} 标题:{r['title']} 学校:{r['school']} 学院:{r['college']} "
                f"截止:{r['deadline']} 可信度:{r['credibility']} 摘要:{r['summary']} 建议:{r['action_suggestion']}"
            )

    if fallback_reports:
        context_parts.append("【最近历史日报】")
        for r in fallback_reports:
            context_parts.append(
                f"日期:{r['report_date']} 路径:{r['report_path']}\n{r['plain_text'][:2000]}"
            )

    context = "\n".join(context_parts)

    if not context.strip():
        return {
            "ok": True,
            "answer": "目前数据库里还没有可用于回答的日报、结构化情报或候选消息。",
            "sources": [],
        }

    system = """你是 csbaoyanclaw 的保研信息问答助手。
你只能基于给定的历史日报、结构化情报和原始群消息回答。
必须区分官方信息、群友经验和待核实传闻。
不能编造没有出现在上下文中的学校、截止时间或材料要求。
回答要简洁，并尽量给出日期、可信度或 msg_id 作为来源。"""

    user = f"""问题：{q}

可用上下文：
{context}

请基于上下文回答问题。"""

    try:
        ans = await call_llm(
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            temperature=0.1,
            max_tokens=4096,
        )
    except Exception as e:
        ans = f"检索到了相关内容，但调用模型失败：{e}\n\n可参考上下文：\n{context[:3000]}"

    return {
        "ok": True,
        "answer": ans,
        "context_chars": len(context),
        "keywords": keywords,
    }



@app.on_event("startup")
def startup() -> None:
    init_db()

    scheduler = BackgroundScheduler(timezone=TZ_NAME)
    scheduler.add_job(
        lambda: __import__("asyncio").run(generate_report(today_str(), AUTO_PUSH_DAILY_REPORT)),
        "cron",
        hour=DAILY_REPORT_HOUR,
        minute=DAILY_REPORT_MINUTE,
        id="daily_report",
        replace_existing=True,
    )
    scheduler.start()
    app.state.scheduler = scheduler



@app.get("/")
def ui_index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/reports")
def api_list_reports():
    rows = db_query(
        """
        SELECT report_date, message_count, candidate_count, pushed, report_path, created_at
        FROM reports
        ORDER BY report_date DESC
        """
    )

    return {
        "ok": True,
        "reports": [dict(r) for r in rows],
    }


@app.get("/api/reports/{report_date}")
def api_get_report(report_date: str):
    rows = db_query(
        """
        SELECT report_date, plain_text, markdown, message_count, candidate_count, pushed, report_path, created_at
        FROM reports
        WHERE report_date = ?
        """,
        (report_date,),
    )

    if not rows:
        return {
            "ok": False,
            "error": "report not found",
            "report_date": report_date,
        }

    return {
        "ok": True,
        **dict(rows[0]),
    }



@app.get("/openclaw/manifest")
def openclaw_manifest():
    return {
        "ok": True,
        "name": "CSBAOYANClaw",
        "description": "计算机保研 QQ 群情报日报 Agent 的本地工具服务。",
        "commands": [
            {
                "name": "generate_today_report",
                "examples": ["生成今日日报", "总结今天到目前为止的保研群信息"],
                "endpoint": "POST /openclaw/command",
            },
            {
                "name": "generate_and_push_today_report",
                "examples": ["生成今日日报并私发 QQ", "总结今天日报并发给我"],
                "endpoint": "POST /openclaw/command",
            },
            {
                "name": "qa",
                "examples": ["今天群里提到了哪些保研信息？", "群里有没有提到中科大夏令营？"],
                "endpoint": "POST /openclaw/command",
            },
            {
                "name": "open_report",
                "examples": ["查看 2026-05-31 日报"],
                "endpoint": "POST /openclaw/command",
            },
        ],
    }


def looks_like_report_command(text: str) -> bool:
    t = text.replace(" ", "").lower()
    return (
        ("生成" in t and "日报" in t)
        or ("总结" in t and "日报" in t)
        or ("今日日报" in t)
        or ("今天日报" in t)
    )


def wants_push_to_qq(text: str) -> bool:
    t = text.replace(" ", "").lower()
    return any(x in t for x in [
        "私发", "发qq", "发到qq", "发给qq", "发给我", "推送", "同时私发", "qq私聊"
    ])


def extract_report_date_from_text(text: str) -> Optional[str]:
    m = re.search(r"(20\d{2}[-/]\d{1,2}[-/]\d{1,2})", text)
    if not m:
        return None
    parts = re.split(r"[-/]", m.group(1))
    return f"{int(parts[0]):04d}-{int(parts[1]):02d}-{int(parts[2]):02d}"


@app.post("/openclaw/command")
async def openclaw_command(request: Request):
    body = await request.json()
    message = (body.get("message") or body.get("question") or "").strip()

    if not message:
        return {
            "ok": False,
            "answer": "请输入 OpenClaw 命令，例如：生成今日日报；生成今日日报并私发 QQ；今天群里提到了哪些保研信息？",
        }

    # 1. 生成日报 / 生成并私发 QQ
    if looks_like_report_command(message):
        push = wants_push_to_qq(message)
        result = await generate_report(today_str(), push)

        answer_lines = [
            "OpenClaw 已调用 CSBAOYANClaw Skill 生成今日日报。",
            "",
            f"- 日期：{result.get('date')}",
            f"- 今日入库消息：{result.get('message_count')}",
            f"- 关键词候选：{result.get('keyword_candidate_count')}",
            f"- 打分候选：{result.get('score_candidate_count')}",
            f"- 核心候选：{result.get('selected_core_count')}",
            f"- 送入 AI 上下文：{result.get('selected_count')}",
            f"- 提取高价值信息：{result.get('item_count')}",
            f"- 是否私发 QQ：{'是' if result.get('pushed') else '否'}",
            f"- 规则兜底：{'是' if result.get('fallback_used') else '否'}",
        ]

        if result.get("llm_error"):
            answer_lines.append(f"- 模型错误：{result.get('llm_error')}")

        return {
            "ok": True,
            "type": "report_generated",
            "answer": "\n".join(answer_lines),
            "report_date": result.get("date"),
            "open_report_date": result.get("date"),
            "report_result": result,
        }

    # 2. 查看某天日报
    date = extract_report_date_from_text(message)
    if date and "日报" in message:
        rows = db_query(
            """
            SELECT report_date, markdown, plain_text
            FROM reports
            WHERE report_date = ?
            """,
            (date,),
        )

        if not rows:
            return {
                "ok": True,
                "type": "report_not_found",
                "answer": f"没有找到 {date} 的日报。",
            }

        return {
            "ok": True,
            "type": "open_report",
            "answer": f"OpenClaw 已打开 {date} 日报。",
            "open_report_date": date,
        }

    # 3. 默认走历史问答
    result = await answer_question(message)
    return {
        "ok": True,
        "type": "qa",
        "answer": result.get("answer", ""),
        "qa_result": result,
    }


@app.get("/health")
def health():
    return {
        "ok": True,
        "service": APP_NAME,
        "target_group_id": TARGET_GROUP_ID,
        "admin_qq_configured": bool(ADMIN_QQ),
        "ai_configured": bool(AI_API_KEY),
        "model": AI_MODEL,
        "report_time": f"{DAILY_REPORT_HOUR:02d}:{DAILY_REPORT_MINUTE:02d}",
        "db_path": str(DB_PATH),
    }


@app.get("/stats")
def stats():
    rows = db_query("SELECT COUNT(*) AS c FROM raw_messages")
    total = rows[0]["c"]

    items = db_query("SELECT COUNT(*) AS c FROM extracted_items")[0]["c"]
    reports = db_query("SELECT COUNT(*) AS c FROM reports")[0]["c"]

    latest = db_query(
        "SELECT id, event_time, raw_message, is_candidate FROM raw_messages ORDER BY id DESC LIMIT 1"
    )
    return {
        "ok": True,
        "total_messages": total,
        "total_items": items,
        "total_reports": reports,
        "latest": dict(latest[0]) if latest else None,
    }


@app.get("/recent")
def recent(limit: int = 10):
    limit = min(max(limit, 1), 50)
    rows = db_query(
        """
        SELECT id, event_time, sender_hash, raw_message, is_candidate
        FROM raw_messages
        ORDER BY id DESC
        LIMIT ?
        """,
        (limit,),
    )
    return {
        "ok": True,
        "messages": [
            {**dict(r), "cleaned_message": clean_message_text(r["raw_message"])}
            for r in rows
        ]
    }


@app.post("/onebot")
async def onebot_event(request: Request):
    init_db()

    payload = await request.json()

    post_type = payload.get("post_type")
    message_type = payload.get("message_type")
    group_id = str(payload.get("group_id", ""))

    if post_type != "message" or message_type != "group" or group_id != TARGET_GROUP_ID:
        return {"ok": True, "saved": False, "reason": "ignored"}

    event_time = int(payload.get("time") or now_ts())
    message_id = str(payload.get("message_id", ""))

    raw_message = payload.get("raw_message") or message_to_text(payload.get("message"))
    raw_message = clean_message_text(raw_message)

    sender = payload.get("sender") or {}
    user_id = payload.get("user_id") or sender.get("user_id")
    sender_hash = anonymize(user_id)

    event_key_source = f"{group_id}:{message_id}:{event_time}:{sender_hash}:{raw_message}"
    event_key = hashlib.sha256(event_key_source.encode("utf-8")).hexdigest()

    candidate = 1 if is_probably_useful(raw_message) else 0

    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO raw_messages (
                event_key, event_time, post_type, message_type, group_id,
                sender_hash, message_id, raw_message, is_candidate, payload_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_key,
                event_time,
                post_type,
                message_type,
                group_id,
                sender_hash,
                message_id,
                raw_message,
                candidate,
                json.dumps(payload, ensure_ascii=False),
            ),
        )

    return {
        "ok": True,
        "saved": True,
        "candidate": bool(candidate),
        "group_id": group_id,
        "raw_message": raw_message[:100],
    }


@app.post("/report/run")
async def run_report(request: Request):
    body = {}
    try:
        body = await request.json()
    except Exception:
        pass

    day = body.get("date") or today_str()
    push = bool(body.get("push", False))
    return await generate_report(day, push)


@app.get("/report/plain", response_class=PlainTextResponse)
def get_plain_report(date: Optional[str] = None):
    day = date or today_str()
    rows = db_query("SELECT plain_text FROM reports WHERE report_date = ?", (day,))
    if not rows:
        return f"{day} 暂无日报，请先 POST /report/run。"
    return rows[0]["plain_text"]


@app.get("/report/md", response_class=PlainTextResponse)
def get_md_report(date: Optional[str] = None):
    day = date or today_str()
    rows = db_query("SELECT markdown FROM reports WHERE report_date = ?", (day,))
    if not rows:
        return f"{day} 暂无 Markdown 日报，请先 POST /report/run。"
    return rows[0]["markdown"]


@app.post("/push/test")
async def push_test():
    msg = f"csbaoyanclaw 测试消息：NapCat → FastAPI → 私聊推送链路正常。时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
    return await send_private_message(msg)


@app.post("/qa")
async def qa(request: Request):
    body = await request.json()
    question = body.get("question", "").strip()
    if not question:
        return {"ok": False, "error": "question is empty"}
    return await answer_question(question)
