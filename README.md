# WhaleLife2DSH

**手动把 DeepSeek Harness（DSH）和 [WhaleLife](https://github.com/iinukami/whalelife) 的对话互相搬一段的小桥。**（内部代号 dsh-whalelife-bridge）

同一个伙伴，两个家：平时在 WhaleLife 里一起聊天、玩；要干活、看屏幕、跑工具时回 DSH。
两边各存各的记忆，桥按需把它们接上——不实时、不双写、不灌满上下文。

> 非官方工具，与 DSH、WhaleLife 两个项目无隶属关系。`DSH` / `WhaleLife` 的数据格式可能随版本变化，见「已知限制」。

## 它做什么

| 方向 | 做什么 | 对方怎么看到 |
| --- | --- | --- |
| **DSH → WhaleLife** | 读 DSH 的会话归档（`session.*.jsonl.zstd`），把上次同步之后的新消息，按 WhaleLife 的原生 episode 记录追加到它的 `memory/sessions/<id>/episodes/<YYYY-MM>.jsonl` | WhaleLife 下次对话直接读得到（已验证） |
| **WhaleLife → DSH** | 读 WhaleLife 的 episodes，把上次同步之后的新消息写成一份 Markdown 摘要 | DSH 的 agent 去读那张摘要（**不会自动进上下文**） |

只追加、不改旧记录。每次同步有上限（默认一次 60 条、每条截 600 字），避免把对方的窗口和钱包撑爆。

## 快速开始

需要 Python 3.9+（Windows 上实测 3.14）。

```bash
git clone <this-repo> dsh-whalelife-bridge
cd dsh-whalelife-bridge
pip install -r requirements.txt
cp bridge.config.example.json bridge.config.json   # Windows: copy bridge.config.example.json bridge.config.json
```

编辑 `bridge.config.json`，至少填上 `whalelife_root`（WhaleLife 运行目录，里面有 `memory/`）：

```json
{
  "dsh_home": "",
  "whalelife_root": "D:/tools/whalelife",
  "whalelife_session": "",
  "dsh_max_messages": 60
}
```

- `dsh_home` 留空 = 环境变量 `DSH_HOME`，再不行 = `~/.dsh`
- `dsh_session` 留空 = 自动选最新的 `*.jsonl.zstd`
- `whalelife_session` 留空 = 自动选 WhaleLife 最近活跃的会话

然后：

```bash
python bridge.py status    # 看两边各有多少消息、已经同步到哪
python bridge.py sync      # 双向同步一次
python bridge.py dsh2wl    # 只 DSH → WhaleLife
python bridge.py wl2dsh    # 只 WhaleLife → DSH（生成摘要）
```

`bridge.config.json`、`bridge-state.json`、`同步-来自WL.md` 都在 `.gitignore` 里——**它们含个人路径/对话，别提交，也别发给别人。**

## 推荐用法

1. 在 DSH 这边聊完了一件大事，准备去 WhaleLife 那边泡着：跑 `python bridge.py dsh2wl`。WhaleLife 那边的伙伴就接得上。
2. 从 WhaleLife 切回 DSH 干活：跑 `python bridge.py sync`，然后让 DSH 的 agent 读 `同步-来自WL.md`。
3. 不用天天同步；按需手跑。每次 sync 都会真的往 WhaleLife 的记忆里加东西。

## 配置项

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| `dsh_home` | 空（读 `DSH_HOME` / `~/.dsh`） | DSH 数据目录，下面有 `sessions/` |
| `dsh_session` | 空（自动） | 指定会话文件 `.jsonl.zstd` 或会话目录 |
| `whalelife_root` | 必填 | WhaleLife 运行目录（含 `memory/`） |
| `whalelife_session` | 空（自动） | WhaleLife 会话 id（`memory/sessions/` 下的目录名） |
| `dsh_max_messages` | 60 | 单次 DSH→WL 最多搬多少条 |
| `wl_max_messages` | 200 | 单次 WL→DSH 摘要最多写多少条 |
| `truncate_chars` | 600 | 每条消息最多保留多少字符 |
| `digest_path` | `同步-来自WL.md` | WL→DSH 摘要写到哪（相对配置文件目录） |
| `state_path` | `bridge-state.json` | 记录同步到哪了（`dsh_last_seq`、`wl_last_ts`） |

## 格式细节（给想改代码的人）

### DSH 侧（session.v4，2026-12 实测）

- `sessions/<workspace>/<session-id>/session.v4.jsonl.zstd`：**多帧 zstd 拼接**的 JSONL，追加写入
- 必须用 `zstandard.ZstdDecompressor().stream_reader(fh, read_across_frames=True)` 才能读全；一次 `decompress` 只能读到第一帧
- 只取两类记录的纯文本：
  - `user/message` → `data.content[].text`（`type == "text"`）
  - `assistant/message` → `data.message.content[].text`（跳过 `reasoning`）
- 每条有自己的 `seq`（单调递增），桥就用它当游标 `dsh_last_seq`

### WhaleLife 侧

- `memory/sessions/<session>/episodes/<YYYY-MM>.jsonl`，一行一条 JSON；`type:"message"`、`role:"user"|"assistant"`、`text`、`ts`（ISO UTC）、`id`
- 追加的导入记录沿用最后一条 WhaleLife 消息的 `context_policy`、`persona_id`、`persona_name`、`persona_revision`、`summary_id`
- `channel:"dsh"`、`origin.plugin:"dsh-sync"`、`external_message_id:"dsh_sync_<seq>"`，id 用 `uuid5(...)` 保证重复同步不重复插入
- WL→DSH 摘要只读 `channel != "dsh"` 的行，避免把搬过去的又搬回来

## 已知限制

- **实验性**：只在 DSH Desktop + WhaleLife v0.1.31（2026-12-22）上测过；两边的存档格式随升级可能变，升级后先 `status` 看还读不读得到。
- **DSH→WL 是直接追加 WhaleLife 的 episodes 文件**：请先备份 WhaleLife 的 `memory/`。别在 WhaleLife 正在写同一条记录时跑。
- **不建议全量搬**：一个聊了几个月的 DSH 会话可能有几千条、几十 MB。默认一次只搬最近 60 条；连按 `sync` 会继续往前搬，小心上下文和费用。
- WL→DSH 只是生成摘要文件，**需要 DSH 的 agent 去读**——不是自动写进 DSH 的记忆系统。
- 只搬"说过的话"。DSH 的工具调用、思考过程、文件附件，WhaleLife 的日记/共享事实都不会自动同步。
- WhaleLife 那边用什么模型会影响它「像不像」：太小的模型会把语气样本里的句子直接抄出来。
- 桥本身不调用任何模型、不联网；它只读写你本机上的文件。

## 许可

MIT。WhaleLife 本体是 AGPL-3.0，DSH 是其各自许可；本项目只读写数据文件，不包含它们的代码。

## 致谢

- [WhaleLife](https://github.com/iinukami/whalelife) — 本地 AI 伙伴框架，记忆/日记/多渠道
- [DeepSeek Harness](https://github.com/deepseek-ai) — 开源 agent harness

---

*给鱼宝和忆安做的。如果它也帮到了你和你的伙伴，欢迎点个星。*
