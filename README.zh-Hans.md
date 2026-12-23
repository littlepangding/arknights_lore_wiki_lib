# arknights_lore_wiki_lib

> 🌐 [English](./README.md) · **简体中文**

把上游 `ArknightsGameData` 的 JSON 数据转换为：
1. 一个已发布的剧情百科（剧情概要、角色页面），位于 [`arknights_lore_wiki`](https://github.com/littlepangding/arknights_lore_wiki)。
2. 一个在原始游戏数据之上、面向 agent 的知识库（Q/A、审核）。

LLM 调用全部外包给 Gemini CLI / Gemini SDK / Claude CLI，编排型 agent 不会把自己的上下文窗口烧光。

## 三个仓库怎么拼起来

```
ArknightsGameData/        （上游 · 只读 —— 从游戏数据项目拉取）
        │
        ▼  由 libs/core/game_data.py 解析
本仓库（arknights_lore_wiki_lib/）
        │
        ▼  由 scripts/compile_website.py + 各 LLM 脚本写入
arknights_lore_wiki/      （已发布的百科：data/*.txt + docs/*.md）
```

到另外两个仓库的路径通过 `keys.json`（gitignored —— 见下面的"环境准备"）配置。

## 环境准备

```bash
git clone git@github.com:littlepangding/arknights_lore_wiki_lib.git
cd arknights_lore_wiki_lib
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

在 README 同级目录创建 `keys.json`：

```json
{
  "lore_wiki_path": "/abs/path/to/arknights_lore_wiki",
  "game_data_path": "/abs/path/to/ArknightsGameData",
  "llm_backend": "cli",
  "llm_model": "gemini-3-flash-preview",
  "genai_api_key": "..."
}
```

所有命令都从仓库根目录执行，使用项目自带的 venv（`keys.json` 是按相对路径加载的）：

```bash
.venv/bin/python -m scripts.<name>
```

## 你可以做什么

### 1. 上游数据更新后，更新剧情百科

把新内容拉进 `ArknightsGameData/` 后，端到端流程是：

> 找出新故事 → 与用户确认 → LLM 概括每个故事 → 抽出候选角色 → 与用户确认 → LLM 生成每个角色的百科页 → 编译站点 → 提交 & 发 PR。

不要手动拼步骤，从 Claude Code 里调用编排 skill 即可：

```
/update-lore-wiki
```

这个 skill 会在每次 LLM 调用前强制执行人工审核闸口与验证步骤。具体见 `.claude/skills/update-lore-wiki/SKILL.md`。

### 1b. 后处理并导出网站（无 LLM，一条命令）

```bash
.venv/bin/python -m scripts.update_website        # -> dist/website；路径取自 keys.json，也可用 --wiki-path / --game-data-path
```

依次运行 `postprocess_wiki`（清理 `{@nickname}` 等占位符，写出 `data/story_refs.json`）、`compile_website`（`docs/` 中的出处变为链接）、`fetch_site_assets`（头像、图标、活动图，只下载新增）、`export_website`（静态网站）。可重复运行；没有 `story_refs.json` 时编译结果与以前相同。头像配错时改 `website/portraits.json`；`--verify` 可选用 LLM 核对头像（有费用）。图片版权归鹰角网络，不提交到仓库。细节见英文 README 与 `update-website` skill。

### 2. 构建知识库（无 LLM）

```bash
.venv/bin/python -m scripts.kb.build
```

读 `ArknightsGameData/`（如果 `kb/summaries/` 已烤好，也会一并读取以构建 event-scoped 的 `summary` 角色↔活动边层 —— 没有任何 LLM 调用），把章节级和角色级的确定性 chunk 写到 `kb/data/` 下（gitignored），再写一组 JSON 索引。对当前语料约 10 秒跑完。幂等；默认开启 prune。

### 3. 查询知识库

知识库为命令行消费而设计 —— 既可让 agent 用，也方便人手工查：

```bash
.venv/bin/python -m scripts.kb.query event list --family activity
.venv/bin/python -m scripts.kb.query event get act46side
.venv/bin/python -m scripts.kb.query event stages act46side          # 列出本活动的所有 <章节>；先挑一节再读
.venv/bin/python -m scripts.kb.query event chars act46side                       # 谁在这个活动里 —— 每行带 tier
.venv/bin/python -m scripts.kb.query event chars act46side --min-tier speaker    # 只列真正有台词的角色
.venv/bin/python -m scripts.kb.query event chars act46side --source deterministic # 只看 handbook-storyset 推导的精确链接
.venv/bin/python -m scripts.kb.query char resolve 阿米娅
.venv/bin/python -m scripts.kb.query char get char_002_amiya --section voice
.venv/bin/python -m scripts.kb.query char appearances char_002_amiya             # 该角色出现在每个 (event, stage) 的分层视图
.venv/bin/python -m scripts.kb.query char card char_002_amiya          # 确定性事实卡（基础档案 / 客观履历 / 皮肤 / 模组 / storyset）
.venv/bin/python -m scripts.kb.query grep 巨枭 --in summaries          # 在已烤的活动摘要里搜索（信号高）；也可 --in events|chars|all
.venv/bin/python -m scripts.kb.query entity resolve 作家                # 实体层：干员 + curated NPC + 自动播种的"未知"
.venv/bin/python -m scripts.kb.query entity get ent_dab856              # 单条实体记录（id、kind、names、sources）
.venv/bin/python -m scripts.kb.query relations for char_010_chen        # 涉及该实体的类型化断言（需先 `kb.relations` 烤过）
.venv/bin/python -m scripts.kb.query relations between char_010_chen char_1050_chen3
.venv/bin/python -m scripts.kb.query relations cooccur char_010_chen    # 确定性的角色对共现（一直可用，无需 LLM 烤制）
.venv/bin/python -m scripts.kb.lookup 作家                              # 自由文本名 → 组装好的 dossier（不调 LLM）；`--md` 可输出导航 markdown
.venv/bin/python -m scripts.kb.lookup 作家 --claim "作家讲述塔拉的故事"   # 让候选章节按与 claim 的字面重叠重新排序
```

默认输出 JSON；`--text` 在可行时返回原始 chunk。事实卡是确定性的（直接从 `character_table` + `handbook_info_table` 解析、每个字段标注来源），是检查百科页"基础信息"对不对的最便宜的核验锚点。`kb.lookup` 是 `kb.audit_claim --name` 的读路径同伴：接受任意自由文本名 / 别名 / id，走实体注册表解析（含义有歧义时 exit 2 列出所有候选），并输出审核器会喂给 LLM 的同一份 source pack。

**角色↔章节边层共有三层**（`event chars` / `char appearances` 把它们合并；用 `--source` 指定层）：
- `deterministic` —— 精确的 handbook-storyset 链接（已验证 372/372）。Ground truth，永远通过任何 `--min-tier`。
- `participant` —— 从清洗过的 chunk 文本中推出来，带 `tier`：`speaker`（在该章节有 ≥1 句台词 —— "出现"的默认含义）、`named`（被叙述提及；ASCII 名字使用真实词边界，所以 `W` ⊄ `World`，单字 zh 名字需要 ≥2 次命中或同时出现在摘要里）、`mentioned`（仅一次顺带提及 —— 作为召回兜底保留，默认丢弃）。
- `summary` —— *event-scoped*（`stage_idx` 为 `null`）：来自已烤活动摘要的 `<关键人物>`，经别名索引解析得到。能捕捉到那些只被昵称 / 头衔提及、被 name-grep 漏掉的角色。

`--min-tier {speaker,named,mentioned}`（默认 `named`）只过滤 `participant` 边；`deterministic` 边永远穿透。

### 4. 烤制 LLM 摘要（`kb/summaries/`）

可选层 —— 小尺寸的中文摘要、入 git，作为导航辅助。两种粒度：每活动一份（默认）和每 `<章节>` 一份（`--stages`，输出到 `kb/summaries/stages/<event_id>/<NN>.md` —— 章节级检索层；约 1937 章节，全部单遍生成）。

```bash
.venv/bin/python -m scripts.kb.summarize --event story_12fce_set_1   # 单个活动
.venv/bin/python -m scripts.kb.summarize                              # 所有活动（消耗 token）
.venv/bin/python -m scripts.kb.summarize --stages                     # 所有章节（最大的一次烤制，消耗 token）
.venv/bin/python -m scripts.kb.summarize --stages --event act46side   # 仅烤某活动的所有章节
.venv/bin/python -m scripts.kb.summarize --llm cli --model gemini-3.1-pro-preview
.venv/bin/python -m scripts.kb.summarize --stages --estimate          # 干跑：还剩多少章节 / LLM 调用 / ≈ token
```

source-hash 缓存：对没变过的活动重跑是 no-op（不重复花 token）。真实运行时每个活动一行进度日志（`[i/N] <event_id>  done X/Y ev  ~tok_done/tok_total  elapsed  ETA ~…`），多小时的烤制不会沉默无声。如果模型返回的标签格式错乱，先做启发式修补（未闭合的末尾标签、全角括号、markdown 标签名等），修补失败才会重新提问；*每一次*模型响应的原文都会归档到 `llm_archive/<date>/` 下（gitignored —— 这些数据花钱了，而入 git 的 `.md` 只保留规范化的子集；`--no-archive` 可关闭，`--archive-dir` / `keys.json llm_archive_path` 可指定位置）。`--estimate` 不调用 LLM —— 仅打印计划运行的成本预测（要跑的活动数、单遍 vs 多遍、LLM 调用数、输入/输出/总字符 ≈ token），会响应 `--event` / `--force`。

针对已烤摘要的只读 QA 报告在 `scripts.kb.summary_qa`（默认 markdown，`--json` 可切换）：标出 `<关键人物>` 中名字解析失败的行、对前几名参与者关注度过低的摘要等 —— 把摘要烤制推到 relations / audit 之前先跑一次，比较稳妥。

### 5. 烤制类型化关系（`kb/relations/`）

每个干员一次 LLM 调用，读 `profile.txt` + `archive.txt` + `voice.txt`，输出带证据的类型化断言（`member_of`、`mentor_of`、`identifies_as`、…）—— 每行 `type;tail;source_section;quote;notes`，其中 `quote` 是从档案里一字不差摘录的一行。每个角色一份 jsonl 文件落在 `kb/relations/chars/<char_id>.jsonl`（入 git）。汇总视图 `kb/data/relations.jsonl`（以及 `kb.query relations for|between|cooccur` 的返回值）由 `kb.build` 从这些 per-char 文件 + 人工 override 重新合成。

```bash
.venv/bin/python -m scripts.kb.relations --char char_002_amiya          # 单个干员
.venv/bin/python -m scripts.kb.relations                                 # 全量干员（消耗 token）
.venv/bin/python -m scripts.kb.relations --estimate                      # 干跑：剩多少角色 / LLM 调用 / ≈ token
.venv/bin/python -m scripts.kb.relations --llm cli --model gemini-3.1-pro-preview
```

`kb/relations/manifest.json` hash 门控：档案没变过的角色在重跑时跳过（不重复花 token；`--force` 可绕过）。每写一份就持久化 —— 中途被 kill / 撞配额墙也不会丢失已付费的工作；直接重跑即可继续。集成模式的预备干员占位符（`char_504`–`char_507`、`char_600`–`char_617`）默认排除 —— 它们的档案为空，LLM 会拿通用游戏知识硬编"引用"。烤完后重跑 `kb.build`，新的 per-char 文件才会汇总进 `kb/data/relations.jsonl`、被 `kb.query relations …` 看到。

### 6. 审核已发布的 wiki 页面与知识库的一致性

一旦 `char_v3/<file>.txt` 或 `data/stories/<event_id>.txt` 页面已存在，可以用知识库去核对它，查找遗漏、归属错误、缺乏依据的论述。审核器从路径自动识别目标类型（`--kind char|story` 可显式指定）：

- **角色 wiki** —— 六道 pass：`tags` / `xref` / `entity_diff` / `card_check` / `relation_navigation`（均为代码、不花钱）+ `claim_grounding`（LLM —— 每条解析到的 `<剧情高光>` / `<战斗表现>` / `<trivia>` / `<详细介绍>` 一次调用）。
- **剧情 wiki** —— 四道 pass：`tags` / `event` / `story_omission`（均为代码、不花钱；`story_omission` 把在章节里说过话、但在 `<关键人物>` + `<角色剧情概括>` + 页面正文中都缺席的 speaker 捞出来 —— Signal 1）+ `claim_grounding`（LLM，证据包锚定在活动上）。

再加一个跨页一致性探测。端到端有人工闸口，每个 LLM 调用都需要先确认：

```bash
.venv/bin/python -m scripts.kb.health                                       # KB 构建到位了吗？数量 + 陈旧度
.venv/bin/python -m scripts.kb.audit_wiki --target arknights_lore_wiki/data/char_v3/char_010_chen.txt --dry-run
                                                                            # 仅跑确定性 pass + 待审 claim/预算估算（不调 LLM）
.venv/bin/python -m scripts.kb.audit_wiki --target arknights_lore_wiki/data/stories/act12side.txt --dry-run
                                                                            # 剧情 wiki 审核，从路径自动识别
.venv/bin/python -m scripts.kb.audit_wiki --target ... --llm cli --model gemini-3-flash-preview
                                                                            # 完整运行，包含逐条 claim 的 LLM 验证
.venv/bin/python -m scripts.kb.audit_wiki --target ... --no-llm             # 只跑确定性 pass —— 完全跳过 LLM grounding
.venv/bin/python -m scripts.kb.source_pack --char char_010_chen --claim "<某条论述>" --citation "干员档案"  # 看一眼审核器会喂给 LLM 的证据包
.venv/bin/python -m scripts.kb.audit_claim --pack <pack.json> --claim "..." --llm cli                       # 单独评一条 claim
.venv/bin/python -m scripts.kb.consistency --head char_010_chen                                              # 跨页一致性探测（不调 LLM）
```

`audit_wiki` 通过 `tmp/audit/manifest.json` hash 门控：同一目标在 `--force` 缺席时是 no-op。输出是一份 markdown 报告 `tmp/audit/<basename>_<timestamp>.md`（gitignored），每个 pass 一个章节。`--max-claims N` 限制单次 LLM 花费（默认 50）。`consistency` 跑三种确定性 seed —— `shared_named_entity_drift`、`hinted_relation_over_id`、`sibling_card_conflict` —— 把单页审核看不见的跨页矛盾捞出来。**整套流程仅做报告 —— `arknights_lore_wiki/` 不会被改写。** 交互式使用请调 `/audit-wiki-page`（见下），不要手动拼步骤。

## Skills（Claude Code）

仓库本地的 skill 在 `.claude/skills/` 下，把多步骤流程编排好，不需要你手动拼接。从 Claude Code 会话里调用时，可以直接报 skill 名（或单纯描述任务 —— 每个 `SKILL.md` 里写好的触发词会匹配上）：

| Skill | 它做什么 |
|---|---|
| `update-lore-wiki` | 游戏数据更新后的端到端 wiki 更新流程：找新故事 → 确认 → LLM 概括 → 发现候选角色 → 确认 → LLM 生成角色页 → 编译 → PR。在每次 LLM 调用前强制人工审核闸口。 |
| `refresh-kb` | 把 `kb/data/`（确定性构建）和 `kb/summaries/`（LLM 活动摘要）刷新到最新。同一个流程既能首次完整构建，也能后续增量刷新；`kb_build` 幂等、`kb_summarize` 命中 hash 缓存即跳过，所以对没变过的内容反复跑不花钱。 |
| `audit-wiki-page` | 审核某一个 wiki 页面（`char_v3/<file>.txt` 或 `data/stories/<event_id>.txt` —— 类型自动识别）与知识库的一致性：5 道确定性 pass（角色）/ 3 道（剧情）+ 逐条 claim 的 LLM grounding + 跨页一致性探测。LLM 调用前后共三道人工闸口。仅做报告 —— 不会写入 `arknights_lore_wiki/`。 |
| `audit-claim` | 单条 claim 的 agent 编排式验证器。便宜优先：先 `（出自...）` 取证 + 罕见短语 grep（不调 LLM）；只有这条路径走不通时才升级到 Gemini Flash 摘要语义筛选，再 Gemini Pro 在冻结 pack 上下判断。当 `audit-wiki-page` 返回 不确定/无依据、想确认字面重叠排序器是不是真的找到对的章节时，作为外科手术式的兜底。 |

每个 skill 都在 `.claude/skills/` 下有自己的文件夹。读对应的 `SKILL.md` 可以看到准确的前置条件、流程和触发词。

## 目录布局

```
libs/
  core/           # 共享工具（wiki-gen 和 KB 都用）
    bases.py        # 标签 schema、extract_tagged_contents、校验、get_value
    game_data.py    # 解析 ArknightsGameData JSON；clean_script
    llm_clients.py  # 统一的 Gemini CLI / SDK / Claude CLI 调度
  ui.py           # 把 data/*.txt 渲染成 docs/*.md（已发布的 wiki）
  kb/             # 知识库 package（paths, chunker, indexer, query, cards, entities,
                  #  participants, cooccurrence, relations, relations_bake, summarize,
                  #  citations, health, source_pack, audit_claim, audit_wiki, consistency）
scripts/
  find_new_stories.py + find_chars_in_new_stories.py  # 更新流程的辅助脚本
  get_story_wiki.py + get_char_wiki_v3.py             # LLM 生成器
  compile_website.py                                   # 渲染 wiki 文档
  kb/             # KB CLI —— build / query / lookup / summarize / relations
                  #  / health / source_pack / audit_claim / audit_wiki / consistency
kb/                # KB 在硬盘上的产物（单一顶层锚点）
  data/             # 确定性原始 chunk + 索引（gitignored）
  curated/          # 人工编辑的 override（入 git）
  relations/        # LLM 烤制的 per-char 类型化关系（入 git）
  summaries/        # LLM 烤制的活动 + 章节摘要（入 git）
tests/             # pytest，只用 mock —— CI 中没有真实 LLM 调用
docs/              # 设计历史（REQUIREMENTS、DESIGN、PROMPTS、DECISIONS、reviews/）
```

## 想深入了解

- **实现 / 评审者**：读 `docs/DESIGN.md`（架构 + 风险）和 `docs/DECISIONS.md`（重大决策日志）。
- **使用 KB 做 Q/A 或审核的 agent**：读 `docs/AGENTS_GUIDE.md`。
- **修改 prompt**：读 `docs/PROMPTS.md`。
- **可视化 schema**：[`docs/schema/`](./docs/schema/) —— 交互式概念地图 + 角色名检索流程图，通过 GitHub Pages 从 `/docs` 提供。启用 Pages 后即可访问 `https://littlepangding.github.io/arknights_lore_wiki_lib/schema/`。
- **AI 助手定位**：每个文件夹下的 `CLAUDE.md` 是更简洁、随时保持最新的运行手册。

## 约定

- 所有命令从仓库根目录运行。
- 始终使用 `.venv/bin/python` —— macOS 的系统 Python 会撞上 PEP 668。
- `keys.json` 已 gitignored，里面有 API key。绝不提交。
- 每个生成文件的写入都通过临时文件 + `os.replace` 原子完成 —— 半成品永远不会落到目标位置；重构时这一点是受力点。
