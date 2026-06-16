# CSBAOYANClaw Skill

CSBAOYANClaw is a Linux-deployed agent for a computer-science 保研 QQ group.

It can:

- collect QQ group messages through NapCat;
- store raw messages in SQLite;
- filter useful 保研 information with local rules;
- call an AI model to generate structured daily reports;
- save Markdown reports;
- push reports to QQ private chat;
- answer questions based on historical reports, extracted information, and raw group messages.

Use this skill when the user asks about:

- 保研 QQ 群情报;
- 今日保研信息;
- 夏令营、预推免、九推;
- 导师招生、推荐入营、优营;
- 报名截止时间、材料要求、排名证明、推荐信;
- 生成日报、私发日报、查看往日日报;
- 查询历史群消息中的保研信息。

## Tool service

The local CSBAOYANClaw FastAPI service runs at:

```bash
http://127.0.0.1:8000
```

If OpenClaw is running inside a Docker network that can resolve the service name, use:

```bash
http://csbaoyanclaw-api:8000
```

Prefer `http://127.0.0.1:8000` when running from the host machine.

Prefer `http://csbaoyanclaw-api:8000` when running inside the same Docker network as the CSBAOYANClaw API container.

## Health check

Before using the tool, check whether the backend is alive:

```bash
curl -sS http://127.0.0.1:8000/health
```

Expected result:

```json
{
  "ok": true,
  "service": "csbaoyanclaw"
}
```

## Main command endpoint

Most user requests can be sent to the natural-language command endpoint:

```bash
curl -sS -X POST http://127.0.0.1:8000/openclaw/command \
  -H "Content-Type: application/json" \
  -d '{"message":"今天群里提到了哪些保研信息？"}'
```

The backend will decide whether the command means:

- generate today's report;
- generate today's report and push it to QQ;
- answer a historical question;
- open a previous report.

## Generate today's report

When the user asks to generate today's report, call:

```bash
curl -sS -X POST http://127.0.0.1:8000/openclaw/command \
  -H "Content-Type: application/json" \
  -d '{"message":"生成今日日报"}'
```

This summarizes all target QQ group messages that have been stored from today 00:00 to the current time.

The backend will:

1. read today's messages from SQLite;
2. clean CQ codes;
3. filter candidate messages locally;
4. score useful information locally;
5. select high-value candidates and nearby context;
6. call the AI model to extract structured information;
7. generate a Markdown report;
8. update the report list.

## Generate today's report and push it to QQ

When the user asks to generate the report and send it to QQ, call:

```bash
curl -sS -X POST http://127.0.0.1:8000/openclaw/command \
  -H "Content-Type: application/json" \
  -d '{"message":"生成今日日报并私发 QQ"}'
```

This will generate the latest report and send the plain-text version to the configured QQ account.

Use this only when the user clearly asks to push or privately send the report.

## Ask questions over historical information

When the user asks a question about historical 保研 information, call:

```bash
curl -sS -X POST http://127.0.0.1:8000/openclaw/command \
  -H "Content-Type: application/json" \
  -d '{"message":"群里有没有提到中科大夏令营？"}'
```

Other examples:

```bash
curl -sS -X POST http://127.0.0.1:8000/openclaw/command \
  -H "Content-Type: application/json" \
  -d '{"message":"今天群里提到了哪些保研信息？"}'
curl -sS -X POST http://127.0.0.1:8000/openclaw/command \
  -H "Content-Type: application/json" \
  -d '{"message":"最近有没有提到推荐入营？"}'
curl -sS -X POST http://127.0.0.1:8000/openclaw/command \
  -H "Content-Type: application/json" \
  -d '{"message":"群里有没有提到报名截止时间？"}'
```

The backend searches:

1. extracted structured items;
2. daily reports;
3. raw group messages.

Then it calls the AI model to answer based on retrieved context.

## List all reports

To list all historical reports:

```bash
curl -sS http://127.0.0.1:8000/api/reports
```

Reports are ordered from newest to oldest.

## Open a specific report

To open a report by date:

```bash
curl -sS http://127.0.0.1:8000/api/reports/2026-05-31
```

The result contains:

- `report_date`;
- `plain_text`;
- `markdown`;
- `message_count`;
- `candidate_count`;
- `pushed`;
- `report_path`;
- `created_at`.

## Natural language examples

If the user says:

```text
生成今日日报
```

Call `/openclaw/command` with:

```json
{"message":"生成今日日报"}
```

If the user says:

```text
生成今日日报并私发 QQ
```

Call `/openclaw/command` with:

```json
{"message":"生成今日日报并私发 QQ"}
```

If the user says:

```text
今天群里提到了哪些保研信息？
```

Call `/openclaw/command` with:

```json
{"message":"今天群里提到了哪些保研信息？"}
```

If the user says:

```text
查看 2026-05-31 日报
```

Call `/openclaw/command` with:

```json
{"message":"查看 2026-05-31 日报"}
```

## Response policy

When answering the user, follow these rules:

1. Clearly state that OpenClaw called the CSBAOYANClaw skill.
2. Do not present QQ group rumors as official truth.
3. Distinguish between:
   - official information;
   - group-member experience;
   - unverified rumors.
4. Mention credibility labels when available:
   - A: official notice, official document, official screenshot, or official link;
   - B: forwarded information with a clear source;
   - C: group-member experience;
   - D: unverified rumor or clue.
5. When available, mention the report date or source message IDs.
6. If the backend returns `llm_error`, explain that the report or answer may be incomplete.
7. If the user asks for a report to be pushed to QQ, only push when the command clearly includes words such as:
   - 私发;
   - 发给我;
   - 发 QQ;
   - 推送;
   - 同时私发 QQ.

## Important notes

The daily report is overwritten by date.

For example, generating the report multiple times on `2026-05-31` updates:

```text
/opt/csbaoyanclaw/reports/2026-05-31.md
```

The QQ private messages are not overwritten. If the user asks to push several times, QQ will receive several messages.

The report summarizes messages that have already been collected into SQLite. If NapCat was offline during a period, messages from that period may be missing.