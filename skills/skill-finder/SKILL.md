---
name: skill-finder
description: 当当前已加载的 skill 中找不到合适工具、不确定本机有哪些 skill 能完成当前任务、或需要跨 Claude Code / Codex / Antigravity / Cursor / Gemini 等所有本地 Agent 目录查找并复用已有 skill 时使用。触发场景：找 skill、有没有现成 skill、其他目录里装过什么、当前能力不够想搜本地技能库。
---

# Skill Finder — 全机跨目录 Skill 查找器

本机多个 Agent 目录（Claude Code、Codex、Antigravity、Cursor、Gemini、CodeBuddy 等）分散安装了大量 skill，当前会话的上下文只看得到自己目录里已加载的那一部分。当现有 skill 不匹配当前任务时，用本 skill 离线扫描全机并按语义挑选最合适的一个直接复用。

## 工作流程

### 1. 用脚本拉取候选列表（省 token，先不读全文）

根据用户任务提炼 1～3 个核心中/英文关键词，运行脚本：

```bash
python3 <本技能目录>/scripts/find.py "<关键词或任务描述>" --json --limit 20
```

- 默认 `--scope active`：只搜**当前可用**目录（用户自建、系统内置、已启用插件），自动跳过市场货架与缓存目录，避免误执行来路不明的缓存内容。
- 自动按真实 `SKILL.md` 去重，同一 skill 同步在多个 Agent 目录时只返回 1 条（`also_in` 标出其他位置）。
- 如果首次没命中，换更宽泛的英文/中文同义词再搜一次；确实需要查市场/缓存目录时，再显式加 `--scope all`。

### 2. 由你做语义筛选

从返回的 Top 20 精简结果（`name`、`agent`、`description`、`skill_md`）中，结合用户真实意图挑出最匹配的 1～2 个：
- **不要**把原始 JSON 原样甩给用户。
- 如果命中的条目来自 `--scope all` 且 `active: false`（市场/缓存），读取或执行前先提示用户来源目录。

### 3. 读取目标 `SKILL.md` 并直接执行

- 读取选中条目的 `skill_md` 路径，按其中的步骤直接帮用户完成任务。
- 如果用户只是想找有哪些相关 skill，直接整理清晰列表（名称、一句话用途、所在 Agent、路径）回复。
- 如果用户后面会高频复用该 skill，可顺手询问是否要软链接/复制到当前 Agent 的 skills 目录。

## 常用示例

```bash
# 搜索视频剪辑/字幕相关 skill（默认仅 active）
python3 scripts/find.py "视频 字幕 ffmpeg" --json

# 扩大到全部目录（含市场/缓存）
python3 scripts/find.py "wechat" --scope all --limit 15

# 人工可读输出
python3 scripts/find.py "playwright"
```
