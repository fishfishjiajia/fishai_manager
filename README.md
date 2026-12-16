# FishAI Manager (Claude Code & Antigravity CLI)

一个本地 Web 工具，用来浏览、整理 **Claude Code CLI**（`~/.claude`）和 **Antigravity CLI (`agy`)**（`~/.gemini/antigravity-cli`）的会话。顶部栏可一键切换数据源。

- **纯 Python 标准库**：不需要 `pip install`，Python 3.8+ 即可运行
- **跨平台**：Windows / Linux（macOS 也可用）
- **多数据源**：原生支持 Claude Code 与 Antigravity (`agy`)，各自独立的回收站、配置编辑与存储统计
- **数据安全**：删除默认进入回收站，可恢复；正在运行的会话不允许删除

## 启动

```bash
# Linux / macOS
./start.sh                 # 或: python3 run.py

# Windows（双击 start.bat，或在终端中执行）
start.bat                  # 或: py -3 run.py
```

启动后会自动打开浏览器，默认地址是 <http://127.0.0.1:8765/>。如果端口被占用，会自动尝试下一个端口。

常用参数：

| 参数 | 说明 |
|---|---|
| `--port 9000` | 指定端口 |
| `--claude-dir PATH` | 指定 Claude 配置目录（默认依次取 `$CLAUDE_CONFIG_DIR`、`~/.claude`） |
| `--agy-dir PATH` | 指定 Antigravity CLI 数据目录（默认依次取 `$AGY_DATA_DIR`、`~/.gemini/antigravity-cli`） |
| `--source auto\|claude\|agy` | 启动默认数据源（默认 `auto`，优先已有目录） |
| `--data-dir PATH` | 回收站存放位置（默认 `~/.fishai-manager`，若已存在 `~/.claude-manager` 则自动沿用；AGY 回收站在 `trash-agy/`） |
| `--no-browser` | 不自动打开浏览器 |
| `--host 0.0.0.0` | 允许局域网访问（**不建议**：局域网内任何人都能读取你的会话） |

## 功能

**会话列表**
- 按项目或全部浏览会话，显示标题、首个提问、提问数/消息数、大小、更新时间，并标出正在运行的会话
- 可按关键字、标签、"N 天未更新"、空会话筛选，支持多种排序
- 批量操作：勾选（支持 Shift 连选）后批量设置标签或删除

**会话详情**
- 完整渲染对话，包括 Markdown、思考过程、工具调用及其输出（默认折叠）、上下文压缩分隔线
- 可查看子代理（subagent）对话
- 可切换是否显示思考过程、工具调用、元信息；可查看任意一条的原始 JSON 记录
- 重命名、设置标签、复制恢复命令（`cd <目录> && claude --resume <id>`）、导出 Markdown、下载原始 JSONL

**全文搜索**：在所有会话中搜索，点击结果直接跳到消息中的匹配位置。可选同时搜索思考过程和工具输入/输出。

**配置与记忆**：编辑 `CLAUDE.md`、`settings.json`（保存前校验 JSON）、各项目的 `memory/*.md`、agents、commands 等文件。

**存储与清理**
- 查看 `.claude` 各子目录的空间占用
- 找出"孤立数据"（会话已删除，但残留的 file-history / session-env / 子代理目录），一键移到回收站
- 提示 `cleanupPeriodDays` 设置：Claude Code 默认会自动删除 30 天未活动的会话

**回收站**：可恢复或永久删除；默认位于 `~/.fishai-manager/trash`（AGY 位于 `trash-agy`）。

## 与 Claude Code 的兼容性

- **重命名**：向会话文件追加一条 `{"type":"custom-title",...}` 记录，与 CLI 的 `/rename` 相同，`claude --resume` 列表中可见。
- **标签**：追加 `{"type":"tag",...}` 记录，格式与 CLI 一致。
- 这两种写入都只在文件末尾追加，不会改动已有内容。
- **删除会话**时，会一起移走它的关联数据：
  - `projects/<项目>/<id>.jsonl`、`projects/<项目>/<id>/`（子代理、工具输出）
  - `file-history/<id>`、`session-env/<id>`、`tasks/<id>`、`todos/<id>-*.json`、`debug/<id>.txt`
- 只读取 `history.jsonl`（输入历史），不会修改它。
- **正在运行的会话**：通过 `~/.claude/sessions/<pid>.json` 加上进程存活检测来识别，这类会话不允许删除。如果重命名一个正在运行的会话，CLI 之后可能写回它自己的标题。

## 与 Antigravity CLI (`agy`) 的兼容性

- **数据读取**：只读查询 `~/.gemini/antigravity-cli/conversation_summaries.db` 获取工作区归属、子代理父子关系、标题和运行状态，并解析 `brain/<id>/.system_generated/logs/transcript.jsonl`（查看原始记录和下载 JSONL 时优先读取完整版 `transcript_full.jsonl`）。
- **重命名 / 标签**：读写 `annotations/<id>.pbtxt` 中的 `title` 与 `tags` 字段（保留 `pinned` / `archived` 等其他字段）。
- **Artifacts 与 Token 统计**：会话详情页自动展示 Token 统计（输入/缓存/输出），并可预览或下载 `brain/<id>/` 下的 Artifact 文件。
- **删除与回收站**：正在运行（`CASCADE_RUN_STATUS_RUNNING` 或存在 `.db-wal`）的会话不允许删除；删除默认将 `brain/<id>`、`conversations/<id>.db*`、`annotations/<id>.pbtxt`、`presence/<id>.lock` 一并移入回收站 `trash-agy/`，可随时恢复。
- **配置与全局提示词**：开放白名单文件（`~/.gemini/config/GEMINI.md` 全局提示词、支持直接新建编辑，`settings.json`、`~/.gemini/config/` 下的 `config.json` / `mcp_config.json` / 规则 / Skills 等），不会暴露 `antigravity-oauth-token` 等凭据文件。

## 安全

- 默认只监听 `127.0.0.1`
- 所有修改类请求都需要携带页面加载时下发的随机令牌，以防其他网站发起 CSRF 请求
- 会校验 `Host` 头，以防 DNS rebinding
- 所有路径参数都会校验，不能访问 `.claude` 以外的文件

## 目录结构

```
fishai_manager/
├── run.py / start.sh / start.bat   启动入口
├── fishai_manager/
│   ├── parsing.py      Claude Code 会话 JSONL 解析
│   ├── store.py        .claude 目录操作
│   ├── agy_parsing.py  Antigravity (agy) 转录与 pbtxt 解析
│   ├── agy_store.py    ~/.gemini/antigravity-cli 目录操作
│   ├── server.py       多数据源 HTTP 服务与 JSON API
│   └── static/         前端（原生 JS，无需构建）
└── tests/              单元测试与 HTTP 测试
```

## 测试

```bash
python3 -m unittest discover -s tests -v
```
