# hermes-dreaming

[![Hermes Agent: Plugin](https://img.shields.io/badge/Hermes%20Agent-Plugin-purple)](https://github.com/NousResearch/hermes-agent)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue)](LICENSE)
[![Hermes: v0.21+](https://img.shields.io/badge/Hermes-v0.21%2B-green)](#安装)
[![Tests](https://github.com/itpartypattaya/hermes-dreaming/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/itpartypattaya/hermes-dreaming/actions/workflows/tests.yml)
[![Release](https://img.shields.io/github/v/release/itpartypattaya/hermes-dreaming)](https://github.com/itpartypattaya/hermes-dreaming/releases/latest)

![hermes-dreaming——为 Hermes Agent 做每夜记忆整理](docs/banner.png)

[English](README.md) · [Русский](README.ru.md) · **中文**

为 [Hermes Agent](https://github.com/NousResearch/hermes-agent) 提供每夜运行的、确定性的**记忆整理（“梦境整理”）**，思路来自 OpenClaw dreaming。

Agent（智能体）的记忆会以两种不易察觉的方式变坏：有用的事实始终没有进入长期记忆；长期记忆又被过时和重复的条目塞满，直到新内容超出字符上限、再也写不进去。每天夜里，一个 Python 脚本会对照 Agent 知道的内容和人们实际说过的话，只有存在需要决定的事情时才唤醒 Agent。规则部分不调用 LLM，脚本也从不写入记忆：建议由 Agent 通过常规的 `memory` 工具落实，并用几行文字汇报。另有一个可选的云端裁判（默认关闭），可以复核规则统计出的提及次数，见[下文](#可选的云端裁判默认关闭)。

## 任务结果与检索记录说明（3.6.0）

配合 holographic **0.20.0 或更高版本**，可以查看已存事实在某项任务中是帮了忙还是误了事；这与事实是否为真、可信度多高是分开统计的：

```bash
python3 skills/dreaming/scripts/dream.py --memory-outcomes
python3 skills/dreaming/scripts/dream.py --memory-explain ATTEMPT_ID --memory-format text
```

记录功能在记忆提供方的配置中开启（`experience: on`；可选 `experience_trace: on`）。在 `dreaming.json` 中加入 `"task_outcomes": true`，常规的每夜报告就会附上只含计数的汇总。默认关闭。它不会额外唤醒模型，也不会发起网络请求；更正的文字不会被复制到别的缓存；可信度、排序和 MEMORY.md 都不会被自动改动。同一次尝试无论修订多少遍，只算一个有效结果；这些始终是 Agent 自己的报告。

默认读取配置中的主事实库。要看某个聊天的单独数据库，必须显式给出 `--memory-store`，并且它已列在 `chat_stores.promote_from` 中；报告从不合并多个库，自 3.7.0 起 JSON 汇总会写明自己来自哪个库（`"store"`）。旧版提供方会返回 `unsupported`，梦境整理的其余部分照常工作。保留期限、删除范围、JSON 输出和限制见 [docs/experience.md](docs/experience.md)。

## 工作原理

![一夜的流程：输入、带筛查的确定性处理、唤醒闸门和 Agent 的回合；旁边是每周一次的提取和遗忘清扫](docs/overview.png)

- **用真实对话来印证。** 只有人们在不同日期提到过某个事实，它才算数。cron 提示词、压缩横幅、网址、不受信任的聊天，以及 Agent 自言自语的话题，都不能印证任何内容。凡是 holographic 事实库能读的语言都支持：中文、日文、韩文和泰文按字符 n-gram 比较，拉丁字母语言按去掉变音符号的词干比较。说法相反的消息不算提到该事实；韩语的“不”常常写在动词里面，因此有一套专门的规则（3.15.0）。
- **评分** 沿用 OpenClaw 的权重（相关性、频率、多样性、新近度、巩固度、丰富度），再加一道印证门槛。
- **与已有记忆比对。** 包括完全一致、声明式别名规则，以及三个方向的词干包含关系。如果候选内容重复了某个条目，但*数字不同*，它就是一次可能的更新（`conflicts`），而不是重复。每个候选都附有最接近的条目、它所在的文件和全文——`memory patch`（Hermes ≥ 0.22）要修改的原文片段就从中截取——以及供 Hermes 0.21 的 `memory replace` 使用的 `old_text` 锚点。
- **筛查。** 机密信息和提示词注入会被隔离。依据有两套：梦境整理自己的规则，以及 holographic 提供方的筛查（18 种语言的凭据、登录名加密码、银行卡号、令牌格式、环境变量赋值、任何语言的指令）；提供方自己只在存入和之后召回时才应用这套筛查。带日期的事件会过期（识别 15 种语言的日期和事件用词，从“14 de noviembre”到“11月14日”），库中几乎相同的事实只向 Agent 展示一次。梦境整理自己的密码规则更严格：一句话哪怕只说明密码保存在哪里，也可能被拦下。
- **唤醒闸门。** 平静的夜晚，cron 任务只输出 `{"wakeAgent": false}`，模型根本不会启动。记忆文件接近字符上限也算有事要做（`memory_pressure`）：核心会拒绝放不下的写入，否则在有人看到那条错误之前，事实就一直记录不下来。
- **丢失守卫。** 如果一夜之间记忆少了一大块，或某个长条目丢了一半，下一份报告会说明并列出消失的条目。被 Agent 压缩、改写、并入其他条目或拆成两条的内容不算丢失，因为它的词语和数字还在 Agent 写下的条目里。移到 `skills/` 或 `notes/` 下的技能或笔记中、只在记忆里留下指引的条目也不算丢失：日记会写明它去了哪里，不会为此唤醒任何人。
- **把反馈交还给检索。** 被你拒绝的事实在事实库里仍保有原来的可信度，提供方的预取（prefetch）会继续把它推出来。这类事实会连同现成的 `fact_feedback(unhelpful)` 调用一起列出，因此以“这不是真的”为由的拒绝（`--wrong`）也能教会检索。
- **确认**（holographic ≥ 0.15.0）。如果人们又说了一遍某个事实——在两个不同的日期，消息包含它的大部分词语，既没有否定它，也没有给出新的数字——它就会连同现成的 `fact_feedback(confirmed)` 调用一起列出，可信度略微上升。Agent 自己的结论（`inferred`）不会这样得到确认：词语相同不等于有人确认，所以它会进入 `confirm_ask`，由 Agent 询问，只有得到肯定答复后才确认（3.8.12；此前由 Agent 自行确认）。你曾经拒绝过的事实也一样：Agent 会来问，你答“是”就撤销拒绝。提到同一话题并不等于又说了一遍，因此确认有意设计得很少（在一个真实的家庭事实库中，58 个事实里一个也没有；宽松的规则会给出 26 个）。它从不唤醒模型。各项还带有事实的 `origin`：`said`、`confirmed` 或 `inferred`（没有人确认过的 Agent 结论，只询问，不写入）。
- **搜索关键词**（可选，holographic ≥ 0.6.1）。事实库要用某个事实里没有的词找到它，只能依靠关键词：同义词、其他词根、译文。没有关键词的事实每晚列出几个（`keywords_needed`），附有现成的 `fact_store update` 调用；提取任务则在添加事实时直接给出关键词。这属于日常打理，从不唤醒模型。关键词与提供方可选的**按语义搜索**（holographic ≥ 0.14）各有分工：语义搜索能找到没有共同词语的另一种说法，但只在其服务端点有响应时有效；关键词存在库里，离线也能用。无论哪种情况，本插件只读文字——向量是提供方的事，不会进入它的 JSON。
- **全库查重**（holographic ≥ 0.19.0）。两个事实用不同的话说了同一件事——同一个话题被描述了两次，个人资料又被每夜提取存了一遍——会在整个库中被找出来，每晚询问一对：“D-17：‘……’和‘……’看起来是同一个事实。要合并吗？”两段文字都完整给出。只有针对这个编号回答“是”才会合并，合并通过 `fact_store merge` 完成，使用的正是你看到的那两个版本；副本的历史保留在留下来的事实之下。夜里不会合并任何东西。如果两者只是一个词换成了另一个（“утром”/“вечером”，即“早上”/“晚上”），或者数字、代号（`srv1` / `srv2`）、人物、“不”字不同，就不会询问。如果一个事实只是比另一个说得更多，则会询问：较长的留下。提取任务刚存入的内容如果只是旧事实的复述、没有新信息，并且提供方给出了提示，它会自行把新的并入旧的。
- **日记**（`memories/DREAMS.md`），记录每个候选的来源依据。

## 每一项都有结果

![候选被写入、被拒绝或稍后再来；记忆条目被删除或得到确认](docs/lifecycle.png)

没有什么会被无休止地追问。一条提升建议要么写入记忆，要么进入拒绝列表（按文字匹配；`dream-reject.py --undo` 撤销拒绝，给出事实 id 时会撤销针对其文字的所有拒绝；如果 180 天后人们又说起它，它会以提问的形式回来，见 `reject_reask_days`）；没有结果的，3 天后再次出现。新事实、冲突和“是否过时”的问题每 14 天最多展示一次。经过“现在还适用吗？”这一问而保留下来的记忆条目——原样保留，或者就地改写并更新了日期——视为已确认，休息 90 天。如果 MEMORY.md 或 USER.md 的某个条目仍在说事实库已经关闭的内容（holographic ≥ 0.8.0：已变更、已结束或已更正），则会立刻询问，无论这个话题被提起得多频繁。只有 Agent 真正作答之后，冷却期才开始计算：中途失败的那一夜，同样的内容会再次展示。

在 holographic ≥ 0.8.0（`stats.fact_history: true`）下，人对某个**事实**的答复会交给事实库，由它保存该事实的历史：“已经不是这样了” → `fact_store end`，“情况变了” → `change`，“那是错的” → `correct`，“忘掉它” → `forget`（不可恢复：事实库中的历史也一并删除），同时移除承载它的记忆条目。答复可能几天后才来，因此 Agent 会先读 `history`：如果文字在此期间变了，就重新询问；在 holographic ≥ 0.42.0（`forget` 需要 ≥ 0.43.0）下，写入时还会把读到的版本作为 `expect` 传入，这样在检查与写入之间发生的变更会让写入被拒绝（`changed_since`），而不会被覆盖。执行 `forget` 之后，事实库只留下一条墓碑记录——只有 id，绝无文字——本技能据此 id 清除自己的副本：最近一次的结果、拒绝列表、冷却记录、日记中的行（自 2.4.0 起带有 `[#<id>]` 标记；更早的行通过事实尚存时建立的行哈希索引查找），以及梦境 cron 任务的日志。每次运行都先做这一步；`no_agent` 任务 `dream-forget-sweep.py` 每 15 分钟做一次，不使用模型。

这项清理只覆盖事实库和上面列出的技能自有副本。它不会改写 Git 提交、外部数据库转储、系统备份或 Hermes 会话历史，这些副本需要另行清理。报告必须区分“已从事实库删除”和“外部副本仍然保留”；重复运行同一清扫并不能越过这条已写明的界限。本技能不会改写仓库历史。

“要合并吗？”这类问题（holographic ≥ 0.19.0）有一个永不重复使用的编号。“是，D-17” → 用展示过的版本执行 `fact_store merge`；如果文字在此期间变了，合并会被拒绝（`changed_since`），问题会重新提出。holographic ≥ 0.34.0 还会拒绝会丢失细节的合并，即只有副本里才有的数字、版本号、主机、地址或“不”字：Agent 会说明将丢失什么，而回答“D-17：合并，我知道”会照样合并（`accept_loss`）。“它们不一样” → `dream-reject.py --not-duplicates D-17`，以后不再询问（`--undo D-17` 可撤销）；如果会话中没有终端，这一对就直接休息 180 天。Agent 的报告里没有提到编号的问题，第二天夜里会再来。合并不是遗忘：日记保留原有的行，只有技能的当前状态会放下那个副本。

## 安装

要求：Hermes Agent ≥ 0.21，Python ≥ 3.9（只用标准库）。

**1. 插件**——一个可移植的 Agent Plugins v1 包（`plugin.json` + `skills/dreaming/`）：

```bash
hermes plugins install hermes-dreaming      # 插件目录中经过审核、固定提交的条目
hermes plugins enable hermes-dreaming
```

请**从插件目录安装，不要从 URL 安装**（见下文）。目录条目对应一个审核过的提交，可能比本页落后几个版本；你装的是哪个版本，看 `~/.hermes/plugins/hermes-dreaming/` 里的 `plugin.json`。下面的 cron 任务绑定的是这个插件自己的技能，因此运行的正是你安装的（也是目录审核过的）那一份。插件技能有自己的命名空间：自 Hermes 0.21.6 起，Agent 在技能索引中看到的名字是 `hermes-dreaming:dreaming`；更早的版本中，它通过 `skills_list` 找到这个技能。加载则使用 `skill_view`。

<details><summary>另一种方式：作为普通技能安装</summary>

```bash
hermes skills install itpartypattaya/hermes-dreaming/skills/dreaming
```

这样技能会放在 `~/.hermes/skills/dreaming/`，并列入技能索引。只有在没有安装插件时，下面的安装脚本才会使用它；请把命令中的路径换成这个路径。

</details>

**2. 门控脚本和配置**

```bash
python3 ~/.hermes/plugins/hermes-dreaming/skills/dreaming/scripts/install.py
```

Hermes 只运行 `~/.hermes/scripts/` 中的 cron 脚本（符号链接会被拒绝），所以安装程序会把三个门控脚本复制过去，用示例生成 `~/.hermes/dreaming.json`，在状态的临时副本上试运行一次，并检查核心、事实来源、云端裁判和 cron 任务。它可以放心重复运行。`install.py --check` 只检查、不改动任何东西——每次更新后都请运行一次，因为 `scripts/` 中的副本可能与技能不一致。它还会指出 Hermes 不会触发的任务：过期超过一小时的（gateway 没有在运行 cron），或没有下次运行时间的。`dream.py --nightly-status` 只回答一个简短的问题：“今晚会运行吗？”（只读；你回答梦境整理的提问时，Agent 会运行它）。

```text
== hermes-dreaming installer ==
   skill:       /home/you/.hermes/plugins/hermes-dreaming/skills/dreaming
   HERMES_HOME: /home/you/.hermes
  ✓ dream-precheck.py in place and identical to the skill copy
  ✓ dream-extract-precheck.py in place and identical to the skill copy
  ✓ dream-forget-sweep.py in place and identical to the skill copy
  ! seeded /home/you/.hermes/dreaming.json from the example — EDIT IT: timezone, trusted_chat_ids, agent_names
  ✓ dry run: fact source: holographic · facts: 0 · human messages in window: 0
  ✓ core gives cron jobs memory natively (Hermes >= 0.21) — the extraction job can use fact_store
  ✓ memory provider 'holographic', fact store present (/home/you/.hermes/memory_store.db)
  ✓ holographic 0.59: cron jobs may write facts; forgotten facts are swept
  ✓ the fact store keeps origins and confirmations — items carry `origin`, the confirm section is on
  ✓ cloud judge off (the default): nothing leaves this machine
  -- night: missing dream-precheck.py — requires configuration (possibly intentionally skipped); run install_cron.py
  -- extract: missing dream-extract-precheck.py — requires configuration (possibly intentionally skipped); run install_cron.py
  -- sweep: missing dream-forget-sweep.py — requires configuration (possibly intentionally skipped); run install_cron.py

== 9 ok, 1 warning(s), 0 problem(s) ==
```

**3. 编辑配置**——这一步没有人能替你做：

```bash
$EDITOR ~/.hermes/dreaming.json    # timezone, trusted_chat_ids, agent_names, fact_source
```

在 `trusted_chat_ids` 列出你的群聊之前，**没有任何群聊能印证记忆**（有意如此：默认不信任）。如果受信任的聊天是论坛，请把不是人在说话的话题列入 `excluded_threads`：Agent 自己的告警、助手之间的桥接、机器生成的卡片。

**4. cron 任务**

```bash
~/.hermes/hermes-agent/venv/bin/python \
    ~/.hermes/plugins/hermes-dreaming/skills/dreaming/scripts/install_cron.py --deliver local --dry-run
# 对计划满意？去掉 --dry-run 再运行一次
```

CLI 没有设置 `enabled_toolsets` 的参数，而 `cron/jobs.json` 是调度器的实时状态，所以任务通过 Hermes 的 Python API 创建。插件技能的限定名直接取自 Hermes 的插件注册表（Hermes 0.22.6 上是 `hermes-dreaming:dreaming`；更早的核心称它为 `agent-plugin-hermes-dreaming-<hash>:dreaming`），因此必须先启用插件。如果 Hermes 改了它的名字，绑定旧名字的任务就会在没有技能的情况下运行：`install.py --check` 会报告过期的技能绑定，`install_cron.py --rebind` 会把任务指向当前名字；三个门控脚本同样优先使用插件自带的 `dream.py`。再次运行 `install_cron.py` 时，如果现有任务的提示词与该角色某个已发布的标准模板完全一致，就会被更新。你自己的改动（哪怕只是空格）、缺失的提示词和未知模板都会保留并给出警告：请与已安装脚本中的 `DREAM_PROMPT` / `EXTRACT_PROMPT` 对照，手动迁移。自 3.16.0 起，自定义提示词需要补上标准提示词已有的三点：把条目中 `call` / `call_on_yes` 的 `expect` 原样传入；处理 `md_decays` 中的 `outdated`；在提取任务中给 `fact_store add` 传入 `dates: "keep"`。不需要 Git 检出，也不需要单独的迁移状态。如果任务加载的技能不是本次安装提供的，脚本会报告；`--rebind` 也能就地把它指向正确的技能，并保留其他附加技能。同步提示词不需要 `--rebind`。默认情况下，计划时间、投递位置、模型和提供方、暂停状态以及运行计数都会保留。显式给出的设置如与现有任务不同，会被报告。要应用这些设置（只应用你给出的那些），请加上 `--update-existing`，例如 `--update-existing --model cheaper-model`。`--inherit-model --update-existing` 会**同时**清除固定的模型和提供方，不能与显式的模型或提供方一起使用。计划时间只支持从 cron 表达式改为 cron 表达式；Hermes 可能会重新计算下次运行时间，并清除待运行状态或配额暂停状态。任何已暂停的任务都不会因此恢复运行。

`--job-id <exact-id>` 把整个操作限制在这一个任务上，包括提示词、重新绑定和设置；不会创建其他角色缺失的任务。如果其他角色的某个任务无法识别或运行模式不对，脚本只会报告，不会妨碍你指定的任务（同一角色的任务仍会妨碍：两者运行同一个门控脚本）。要选择多个任务，可重复使用该参数。重复的任务会列出 id 和活动数量。对有重复任务的角色，不指定目标的更新会被拒绝：请用明确的 id 选择要维护哪些任务。不会自动删除任何东西。

更新插件后，先运行 `--upgrade --dry-run`，再去掉 `--dry-run` 运行一次：它会修复复制出去的门控脚本、同步任务，并单独做一次最终的 cron 和门控检查。写入门控脚本之前，所有目标、配置和参数都会先检查；应用之前会先用 Hermes 的公开接口校验计划时间。如果门控脚本副本已过期，不带 `--upgrade` 的直接运行会被拒绝。这是分步执行的工作，不是原子事务：一旦失败就停止后续写入，报告已完成的部分，之后可以重试。事实来源、记忆和裁判的额外检查请用 `install.py --check`。`--hermes-home <path>` 为文件、注册表和 cron API 选定同一个主目录；只选择解释器并不会选定数据目录。

用 `--dry-run` 可以预览实际会创建和更新什么，包括任务 id、改动的字段和标准提示词的差异。它读取 `cron/jobs.json` 的快照，不导入 cron API，也不写入任何东西；它不会为之后的应用锁定这一状态。运行安装程序时请不要同时修改 cron 配置：Hermes 的公开更新 API 没有条件更新。安装程序会在更新前重新读取，发现改动就跳过，但无法排除所有竞争情况。`install.py --check` 把过期的标准提示词报告为问题，把自定义或未知的提示词报告为警告，还会报告每个角色的运行模式、暂停或终止状态以及重复任务。同一角色有多个活动任务、或运行模式不对，属于问题；缺少可选任务和任务已暂停，属于警告；仅仅技能绑定正确，并不说明任务会运行。`--force` 会显式创建额外的任务，并就数量给出警告；它不能与指定任务、重新绑定或更新设置同时使用。用 `--deliver telegram:<chat_id>:<thread_id>` 可以在聊天中接收报告，用 `--extract-schedule ""` 可以不安装提取任务。第三个任务是 `no_agent` 任务（`--sweep-schedule`，每 15 分钟一次），负责清理事实库已遗忘的事实在梦境整理中的副本——不使用模型，没有清掉东西时不输出任何内容；`--sweep-schedule ""` 可跳过它。空的计划时间只对本次运行有效：现有任务仍保持启用，安装程序会列出它们。要停止今后的运行，请用 `hermes cron pause <exact-id>`；它不会取消已经在进行的那一次。

如果希望长期只保留部分任务，请在 `dreaming.json` 中设置 `"cron": {"expected_roles": ["night", "sweep"]}`。可用的角色是 `night`、`extract`、`sweep`；默认是全部三个，`[]` 表示有意一个都不要。安装程序和检查程序共用这条策略。排除某个角色不会暂停现有任务：仍在活动的会被报告。配置无效就是错误，绝不会因此退回到创建全部任务。不需要另外的提示词或意图文件。提取任务每周运行一次成本很低——对小家庭来说，每晚运行多半只会回答 `[SILENT]`。

任务会一直使用创建时的技能名。这个名字来自 `plugin.json` 中插件的 `name`（旧版核心名字里的哈希也由它得出），因此更新和重新安装插件都不会改变它。如果停用或删除插件，任务就会在没有技能的情况下运行，Hermes 会在每夜报告开头写上 `⚠️ Skill(s) not found and skipped`。`install.py --check` 会指出这样的任务；请重新启用插件，或针对你保留的那份安装运行 `install_cron.py --rebind`。这项检查要读取 Hermes 的插件注册表，所以请用 Hermes 自己的解释器运行（`~/.hermes/hermes-agent/venv/bin/python`）——普通的 `python3` 只会得到一条“无法判断”的警告。

### 从插件目录安装，不要从 URL 安装

```bash
hermes plugins install hermes-dreaming      # 插件目录中经过审核、固定提交的条目
```

`hermes plugins install itpartypattaya/hermes-dreaming` 会把 HEAD 当作自定义的、未经审核的来源安装，而下一次 `plugins update` 会执行 `git pull`，越过固定的 SHA。今天的代码是一样的，明天的可信程度就不同了。

### Docker

在容器安装中，路径不同：插件位于 `/opt/hermes` 之下（或 `HERMES_HOME` 指向的位置），Hermes 自己的解释器是 `/opt/hermes/.venv/bin/python`。请用这个解释器、并以 gateway 运行时的 uid 来运行安装程序：以 root 身份执行 `docker exec` 会让 `cache/*.json` 归 root 所有，gateway 自己运行时就会把它们当作不存在。脚本在可能时会恢复原来的所有者，但一开始就用正确的用户运行更稳妥。

### 在启用云端裁判的情况下升级到 3.17

自 3.17.0 起，插件不再读取 `~/.hermes/.env`，裁判的密钥也有了自己的名字。在你完成[如何启用](#如何启用)中的步骤之前，裁判没有密钥：每夜只按规则运行，第三个这样的夜晚会发出告警。如果裁判处于关闭状态（默认），什么都不用做。

### 从 2.0 升级

2.0 把任务绑定到普通的 `dreaming` 技能。安装插件后，请重新执行第 2 步（门控脚本有变化），然后带 `--rebind` 执行第 4 步：现有任务会切换到插件的技能，计划时间、投递位置和历史都不会丢失。

### 从 1.x 升级

版本 1 的安装方式是把仓库直接克隆到 `~/.hermes/skills/dreaming`。版本 2 把技能放在 `skills/dreaming/` 中，因此在那里执行 `git pull` 会让 `SKILL.md` 深藏一级。请把旧的克隆移走，按第 1 步安装，重新执行第 2 步（门控脚本会被替换），再带 `--rebind` 执行第 4 步，让现有任务指向插件的技能。你的配置和 `~/.hermes/cache/` 中的状态保持不变。1.x 任务的 `allow_memory` 标志自 Hermes 0.21 起不再使用，保留或删除都可以。

## 等待人工批准的写入

如果你的 Hermes 设置了 `memory.write_approval: true`，来自 cron 会话的写入会返回 `success: true, staged: true`，而磁盘上的文件并没有变化：条目会留在 `pending/memory/` 中，直到你批准。每次运行都会读取这个队列，因此已在等待的候选不会再次提出，正等待删除的条目也不会被询问；队列又大又旧时，会发出 `pending_writes` 告警。由此有两点需要注意：

- 每夜报告说的是“已提交审批”，而不是“已保存”——请以此为准；
- 为了事实库而启用 **holographic 提供方**，会打开第二条写入通道，审批闸门**并不**覆盖它：`fact_store` 直接写入 `memory_store.db`，cron 中也是如此，之后它的预取会把这些事实带进普通对话。如果开着审批闸门，请考虑 `fact_source: none`（每夜的记忆检查仍然有效）—— `install.py --check` 也会明确提醒这一点。

## 事实来源

梦境整理处理的是*候选*事实；它们从哪里来，由 `dreaming.json` 中的 `fact_source` 决定。

| `fact_source` | 事实在哪里 | 提取任务 | 说明 |
|---|---|---|---|
| `holographic`（默认） | Hermes holographic 提供方的 SQLite 库（`memory_store.db`，或 `plugins.hermes-memory-store.db_path`） | ✅ 通过 `fact_store` | 用 `memory.provider: holographic` 启用；请使用 **0.8.0 或更高版本**——0.2.0–0.7.x 会拒绝 cron 任务的所有 `fact_store` 写入，提取和关键词都存不进去（`install.py --check` 会警告）。⚠️ 它**已于 2026-10-11 离开 Hermes 核心**（Hermes v0.21.7）：`hermes update` 会从插件目录安装插件 [itpartypattaya/hermes-plugin-holographic](https://github.com/itpartypattaya/hermes-plugin-holographic) 来替代它。目录条目固定的版本可能不是最新的——`install.py --check` 会说明你装的是哪个版本；如果那次安装失败、记忆因此关闭，请看该插件 README 的“Memory went off after `hermes update`”一节。在 holographic 的 `scope: user / chat / thread` 下，事实存放在每个用户或每个聊天各自的文件中，梦境整理默认不读取，cron 任务也什么都存不了——报告会说明这一点；见[每个聊天一个数据库](#每个聊天一个数据库)。本技能的其他方面都不受影响 |
| `sqlite` | 任意 SQLite 表：`fact_store_path`、`fact_table`、`fact_columns` | — | 用于你自己的导出；以只读方式打开 |
| `jsonl` | 每行一个 JSON 对象，UTF-8：`fact_store_path`、`fact_columns` | — | 最简单的导出格式。不是 JSON 的行或被截断的最后一行会被跳过并给出警告；其他编码的文件，或没有一行可读的文件，会报告为无法读取，绝不会被当作空的事实库 |
| `none` | 没有事实库 | — | 只处理记忆文件：“现在还适用吗？”、填充程度、丢失守卫 |

`fact_columns` 把你的名称映射到 `id` 和 `content`（必需），以及 `created_at`、`updated_at`（ISO 格式；`17.11.2026 09:30` 按 UTC 读取；或以 s/ms/µs/ns 为单位的 epoch，数字或字符串均可）、`category`、`tags`（字符串或列表）、`trust`（0..1）。例如：`{"fact_source": "jsonl", "fact_store_path": "exports/facts.jsonl", "fact_columns": {"content": "memory"}}`。

托管式提供方（mem0、Honcho、Supermemory、RetainDB）在自己的服务器上提取和去重；要读取它们，就得在 cron 任务里放 API 密钥，收益却很小，所以没有做适配器。如果你仍想用对话来印证它们的事实，请导出为 `jsonl`。

### 额外的事实来源

`dreaming.json` 中的 `extra_fact_sources` 可以在上述主来源*之外*读取更多事实库。每一项都只读，接受 `sqlite` 和 `jsonl` 来源的格式，并有自己的 `fact_table` 和 `fact_columns`：

```json
"extra_fact_sources": [
  {"label": "kanban", "fact_source": "jsonl", "fact_store_path": "state/kanban.jsonl", "fact_columns": {"content": "memory"}}
]
```

`label` 是一个简单名称（`A-Z a-z 0-9 _ . -`），在列表中唯一，也不能与现在或以前提升过的聊天库的键相同（见[每个聊天一个数据库](#每个聊天一个数据库)），否则两者会产生相同的 id。该来源的事实使用 id `<label>#<id>`（`kanban#17`、`kanban#card-3f2b`），并带有标记 `source: <label>`，报告和 `dream-reject.py` 由此区分它们。行的 id 同样是简单标记：`A-Z a-z 0-9 _ . -`，最多 64 个字符——数字、单词、slug 或 UUID。键不符合要求的行（链接、自由文本）会被略去并给出警告，警告只计数，从不打印内容：因为 id 会原样进入每夜的 JSON 和 Agent 的提示词，而筛查只读正文，会漏过它。规则如下：

- **印证**：与主来源的事实一样，由普通的受信任消息印证。
- **提升**：只通过 `memory` 工具。绝不使用 `fact_store` 或 `fact_feedback`，也不写入确认、关键词、合并、冲突或衰减，因为它们的 id 在 holographic 库中不存在。它们也不参与家庭和规则的上下文。
- **裁判**：绝不发送给外部裁判，无论 `judge.send_*` 列了什么（原因 `extra_source`）。
- **重复**：近似重复只在同一来源内合并显示；一个来源的事实不会遮住另一个来源的事实。
- **错误**：无效的项（标签缺失、重复、不是简单名称或与聊天库的键相同；未知的 `fact_source`；没有路径；`fact_table` 不是简单的 SQL 名称；`fact_columns` 不是由列名组成的对象）会得到警告并被忽略，与 `exclude_patterns` 相同。来源缺失或无法读取时给出警告并跳过，当夜照常进行。`tags` 或 `category` 的值不是文本（而是数字）时，按文本读取。
- **你会看到什么**：试运行为每个来源打印 `extra sources: <label> N facts`；JSON 报告带有 `extra_sources`（`[{label, facts}]`），没有配置任何项时不出现。当夜没有读到的来源——缺失、无法读取，或因为主库先失败而根本没有打开——显示为 `not read`（`{label, error: "not read"}`），而不是 0 个事实。`install.py --check` 为每一项打印一行（存在、不存在、无法读取或被忽略）。
- **计数**：`stats.facts` 不包含它们，仍只统计主来源和已提升的聊天库；各来源的数量在 `extra_sources` 中。
- **遗忘**：遗忘清扫只跟随 holographic 库及其聊天库的墓碑记录。从额外来源删除的卡片，其副本仍会留在日记、拒绝列表和梦境任务的日志中，与从上面的 `sqlite` 或 `jsonl` 来源删除的事实一样。
- 没有这个键时，一切照旧。

### 每个聊天一个数据库

holographic 在 `scope: chat`、`thread` 或 `user` 下，为每个聊天（话题、用户）保留一个数据库——为许多互不相关的群组服务的机器人由此把它们分开。记忆文件则是所有聊天共用一份，所以除非你明确要求，梦境整理不会读取这些数据库；即使要求，也分两步：

```json
"chat_stores": {"read": true, "promote_from": ["telegram:-1001234567890", "telegram:-1001234567890:42"]}
```

- `read`——每个数据库在报告中只以计数出现（事实数、新事实数）：不读取也不显示任何文字，也没有 id。
- `promote_from`——哪些聊天（`scope: thread` 时为话题，`scope: user` 时为用户）的事实参与整理。每个事实**只由它自己的聊天**印证，而那个聊天的消息也不印证其他任何内容。被提升的事实一旦写入记忆，所有聊天都能看到——请只列出你确实希望如此的聊天。在 `scope: user` 下，插件按本轮发言人归档事实，但 Hermes 不保存每条消息的发送者：用户的事实由该用户自己会话中的消息来印证（在群组中，以会话所有者代表发言人）。

这类条目带有 `store` 以及形如 `telegram--1001234567890#17` 的 id；Agent 只通过 `memory` 写入它们（cron 会话无法访问某个聊天的数据库），而“忘掉它”要在那个聊天里说。提取仍然只写入共享库。信任规则不变：`trusted_chat_ids` 中的聊天（以及私聊，除非设置了 `trust_private_chats: false`）仍会印证共享事实和记忆条目——如果机器人为许多互不相关的人服务，请只信任所有者自己的聊天。

可选的任务结果实时报告和检索记录说明（没有第二份文字缓存，也不调用模型）：[docs/experience.md](docs/experience.md)。这些报告不会改变可信度或排序。

### 可以送往你电脑的事实（事实桥）

holographic 的事实桥（holographic ≥ 0.49.0）在这个事实库与所有者电脑上的 holographic-memory 之间传递事实；只有所有者批准了那段确切的文字，事实才会离开。当插件配置表明有一对连接从这里发送（`config.yaml` 中的 `bridge_received.<pair>.send_from`）时，每次运行都会询问插件有多少事实在等待（在 `$HERMES_HOME/plugins/holographic` 中执行 `python -m bridge_endpoint candidates`，不带 stdin），并且**只保留数量**（JSON 中的 `bridge`、`stats.bridge_waiting`）：没有文字，也没有地址。等待中的事实本身就算有事要做，所以即使当夜没有别的内容，也会唤醒 Agent，报告用一行说明有多少在等待。这句话只说一次：只有队列中加入了新事实，或距上次已满一周时才会再说（3.13.1）；如果说这句话的那一夜没有得到 Agent 的回应，则第二天夜里再说。为此，运行时会保存等待中事实的单向键，不含地址。事实本身只在所有者与 Agent 的私聊中、并且所有者主动要求时才显示（“мост”、“bridge”；旧说法“обмен”也有效）；Agent 会先自行排除技术性的和不重要的事实，再就其余的询问一次（3.14.0，配合 holographic ≥ 0.50.0）：插件的 `fact_bridge` 工具在那一刻加载文字，并记录所有者的答复（SKILL 第 7f 步）。每夜报告从不携带这些事实，因为报告可能会发到群组或话题里。没有这样的连接时，这一步什么也不说，也不启动任何进程；`dreaming.json` 中的 `"bridge": {"enabled": false}` 可以关闭它，`plugin_dir` / `python` 可以指向其他位置。带照片的一轮对话会把 Hermes 注入的召回内容保存在消息行本身之中；整理和提取在读取消息时都会去掉那个 `<memory-context>` 块，因此召回的事实——包括从电脑收到的——绝不会被当成所有者说的话，也不会从那里再次存入。

## 可选的云端裁判（默认关闭）

规则的做法是：当一条消息与某个事实共有足够多的词语时，就认定它提到了该事实。这样便宜、可预测，却经常出错：“Гоша тренирует юниоров”（戈沙训练青年队）被算作提到了“Гоша не пьёт кофе”（戈沙不喝咖啡），一份粘贴进来的报告则会算到它沾边的每个事实头上。在一个冻结的、包含 360 对的测试集上，规则计入的配对中只有 37% 是真正的确认。每一次误判都会把某个事实往记忆里推，或者告诉事实库人们一直在说它。

裁判就是针对这些配对的第二意见。对规则计入的每一对（事实，消息），它只问决策模型一个问题——这条消息是确认该事实、与之矛盾，还是两者都不是？——如果答案是有把握的“否”，就把这一对从计数中去掉。它绝不会增加配对：哪些是候选仍由规则决定，没有裁判的夜晚与以前的决定完全一样。它默认关闭；关闭时，代码根本不会加载，也没有任何内容离开本机。

![有云端裁判参与的一夜：规则统计配对，允许离开的配对送往 Jev（OpenAI 为后备），有把握的“否”去掉一对；shadow 只报告，veto 重新决定当夜；覆盖不到一半的夜晚不应用否决](docs/judge.png)

### 有裁判参与的一夜

1. 规则照常决定当夜的结果，并记下自己计入的每一对。
2. 每一对允许离开的内容（见下文）送往第一个提供方：只有事实的文字和这个人自己说的话，附上这个问题和这三个答案——阈值就是用这套措辞测定的：

   ```text
   Does the message confirm the fact, contradict it, or neither?
   confirms     the message confirms the fact: the same person or thing, and the fact still holds
   contradicts  the message contradicts the fact: it says the fact is not true or no longer true
   unrelated    the message is about another person or thing, or neither confirms nor denies the fact
   ```

3. 模型选出一个答案，并返回每个答案的概率。答案不是 `confirms`、且置信度不低于 `tau`（默认 0.50），就是一次否决。不符合格式的答案不予采用；如果有第二个提供方，这一对会再送去一次。
4. 在 `shadow` 模式下，当夜发布的是规则的决定，报告（`stats.judge`）说明裁判否决了多少对、会改变多少决定。在 `veto` 模式下，去掉被否决的配对后重新决定当夜，并发布这一结果——提升、确认、事实衰减、拒绝之后的“又说起”、新事实和冲突、引用的证据。关于记忆条目的提问（`md_decays`）从不受否决影响。
5. 如果当夜裁判对可发送配对的答复不到一半，或所有提供方都不可用，就完全不应用否决（`effective: degraded`）。出现三个这样的夜晚、其间又没有连续两个正常的夜晚，就会发出 `judge_degraded` 告警（每周最多一次），密钥丢失或网络中断不会无人察觉。

### 模型

决策模型是通过 API 提供的分类器：它读一段文字，从给定的答案中选一个，并返回每个答案的概率。它不写任何文字，几百毫秒内作答，每次调用只花远不到一美分。目前支持两个；`providers` 中排在第一的先问，只有它没有给出可用答案时才问第二个。

| | Jev（`jev`） | OpenAI Decisions（`openai`） |
|---|---|---|
| 开发与服务方 | TypeSafe；由 OpenRouter 提供（`/api/alpha/decisions`，alpha API） | OpenAI（`/v1/decisions`，自 2026-10-06 起公开测试） |
| 模型 | `typesafe/jev-1.14` | `gpt-6-luna` |
| 密钥 | `DREAMING_OPENROUTER_API_KEY` | `DREAMING_OPENAI_API_KEY` |
| 每次调用的费用（实测） | 约 $0.00002（OpenRouter 会报告扣费） | 约 $0.00002（约 210 个输入 token，每百万 $0.10；输出免费） |
| 延迟（实测，中位数 / 95 百分位） | 约 280 毫秒 / 0.4–1 秒 | 约 290 毫秒 / 约 0.4 秒 |
| 去掉的错误确认（留出集） | 84%（142 / 169） | 75%（127 / 169） |
| 误去掉的真实确认（留出集） | 0 / 101 | 0 / 101 |
| 计入的配对中真实确认的比例 | 0.37 → 0.79 | 0.37 → 0.71 |
| 按语言统计，去掉的错误确认（ru / en / zh） | 76% / 94% / 85% | 68% / 87% / 74% |
| 数据条款（按其 2026 年 10 月的文档） | 不用于训练；零保留仅限企业版 | 为监控滥用最多保留 30 天；零保留需获批准；默认不用于训练 |

Jev 排在前面，是因为在同样零误伤的情况下，它去掉了更多错误确认；OpenAI 是后备，用于 Jev 的 alpha API 中断或变更的夜晚。在把家庭聊天发给它们之前，请自行查看提供方的现行条款：发出去的内容无法收回。

测定方法：在写下这些代码之前，两个提供方都回答了 921 对，这些配对的准备方式与插件完全相同——561 对用于选择阈值，之后是一个单独编写（由另一个模型用俄语、英语和中文写成）、并在首次运行前冻结的 360 对留出集。`tau` 0.50 是试过的最低值；规则是选取错误否决不超过 5%、丢失确认不超过 10% 的最低阈值，两个提供方在这个值上就都达标了。发布之前，插件本身重放了这些记录下来的答案，否决的配对逐一相同。整个测定花费 $0.023。

它不能证明什么：留出集由模型编写，没有经人检查，而真实的对话比写出来的例子更杂乱。要了解它在你自己的聊天上表现如何，请用 `shadow` 和标注过的样本（见下文）。在 3.2.0 的实验中先试过本地模型：Laya（多语言，跑在 CPU 上）是所有模型中最弱的；mDeBERTa-xnli 单独使用时更好，但作为否决几乎没有额外作用——因此才有了这个默认关闭的云端选项。

### 如何启用

```json
"judge": {"mode": "shadow", "providers": ["jev", "openai"], "send_from": "trusted", "send_sources": ["telegram"]}
```

裁判的密钥有自己的名字。把值写入 `~/.hermes/.env`：

```
DREAMING_OPENROUTER_API_KEY=…
DREAMING_OPENAI_API_KEY=…
```

再把名字列入 `~/.hermes/config.yaml`，这样 Hermes 才会把它们传给 cron 脚本：

```yaml
terminal:
  env_passthrough:
    - DREAMING_OPENROUTER_API_KEY
    - DREAMING_OPENAI_API_KEY
```

常见的 `OPENROUTER_API_KEY` / `OPENAI_API_KEY` 在夜里不起作用：Hermes 不会把它们交给自己启动的任何脚本，这个列表也不能放行它们。在你自己的 shell 里手动运行时则可以用。列入清单的变量，Agent 在终端中运行的命令也能看到，所以请使用单独的、消费上限较小的密钥。

插件从不打开 `.env`，密钥也从不打印、不写入日志、不写入任何地方。`install.py --check` 会显示模式、配对可以发往哪里，以及上一夜是否有每个密钥；在启用裁判后的第一夜之前，它会说明自己还无法得知。不符合格式的配置段会关闭裁判，并说明原因。

### 哪些内容会离开本机

- **只来自你列出的范围。** `send_from` 是 `"trusted"`（受信任的群聊，以及在 `trust_private_chats` 开启时的私聊）或聊天 id 列表；`send_sources` 指定会话来源（`telegram`……）；`send_fact_stores` 指定哪些已提升的聊天库的事实可以发送，且只配该聊天自己的消息；`send_no_chat_sessions` 允许没有聊天信息的会话。默认什么都没有列出。
- **只有事实和这个人自己说的话。** 事实按存储的原文；消息去掉回复引用，展开语音转写，去掉链接（无论有没有 `https://`）和形如 `[…]` 的系统方括号内容。没有 id、发送者或时间。文字中的人名会随之离开。
- **不发送有风险的，也不发送过长的。** 文字中含有机密或指令的配对留在本机，过长的也一样（事实超过 400 个字符，话语超过 600 个字符）——这样的配对仍然计入，只是没有裁判结果。在活跃的聊天中，长篇粘贴的消息占规则计入内容的很大一部分，而裁判看不到它们。
- **发给谁。** `jev` 发给 OpenRouter，`openai` 发给 OpenAI；两个都列出时，同一对可能两边都收到。

### 限制、故障与文件

- 每夜最多 `max_attempts`（250）次调用、`max_cost_usd`（$0.05，按提供方报告的价格；软上限——最后一次调用可能会超过）和 120 秒，且绝不超过门控脚本的截止时间。只以 HTTPS 访问固定端点，不走代理，不跟随重定向，答复最大 64 KB。没有密钥或密钥被拒绝的提供方，到下一夜之前都不再使用。格式不对的答复、缓存或健康文件只是不可用，不会造成致命错误；裁判内部的其他任何故障，都会把当夜交还给规则。
- 它的文件位于 `~/.hermes/cache/`（权限 0600）：`dream-judge.json`——裁判结果，保留 90 天，以哈希为键，含事实 id 而不含文字，只在同一对、文字相同且提供方仍在列表中时复用；`dream-judge-journal.jsonl`——发送过的每一对的原样内容和每夜的一条记录，保留 90 天，供你检查；`dream-judge-health.json`——每夜一行；`dream-judge-export-manifest.json`——最近一次的检查样本，保留到评分为止（最多 90 天）。关闭裁判的夜晚会删除日志文件和健康文件；遗忘清扫会从所有这些文件中移除已遗忘的事实（即使裁判已关闭），以及消息中说到它的配对。这样的消息也不会再作为另一个事实的证据发送（在被拦下的配对中记为 `forgotten`）；换了说法的则识别不出来。
- 不联网的情况：`--dry-run` 只读取裁判的缓存，什么都不发送；`--explain` 不加载裁判；`--judge-replay FILE` 根据记录下来的答案作出判断（JSON 行 `{"provider", "fact", "words", "response"}`），不写入裁判的任何文件。真正的一夜——门控脚本、`hermes cron run`、不带 `--dry-run` 的 `dream.py`——会发送。

### 从 shadow 到 veto

先用 `shadow` 运行几周，然后取一份盲样：`dream.py --judge-export sample.jsonl` 为每个事实写出一对裁判评过的内容，每行只有 `{"id", "fact", "message"}`。在一个 JSON 行文件中给每一行加上标签 `{"id", "label"}`——`S`（确认）、`C`（矛盾）、`U`（都不是）或 `?`（留给别人决定）——然后运行 `dream.py --judge-score labels.jsonl`。当错误否决的 95% 上界不超过 10%、丢失确认的不超过 20%、覆盖率不低于 90%，并且没有错误否决改变过决定时，它回答 `ready`；当错误否决的下界超过 10% 时，回答 `not_ready`；其余情况回答 `continue`——请继续标注。如果后备提供方给出了五分之一以上的结果，`judge.providers` 中的每个提供方都必须单独达标，第一个也不例外。只有得到 `ready` 时，才把 `mode` 切换为 `veto`。

## 手动使用

```bash
S=~/.hermes/plugins/hermes-dreaming/skills/dreaming/scripts
python3 $S/dream.py --dry-run                 # 今晚会展示什么；不写入任何东西
python3 $S/dream.py --explain 42              # 事实 42 为什么得到这个分数
python3 $S/dream.py --forget-sweep            # 清理事实库已遗忘的事实的副本
python3 $S/dream-reject.py 42 --reason "too long for memory"   # 不写入记忆；事实本身仍受信任
python3 $S/dream-reject.py 42 --reason "thread was closed" --wrong   # 不是真的（或已不是）：检索应降低对它的信任
python3 $S/dream-reject.py --list             # 哪些不再询问，有多久了
python3 $S/dream-reject.py --undo 42          # 撤销拒绝（按记录键或事实 id）
python3 $S/dream-reject.py --from-report --reason "duplicates the system prompt"   # 手动清理之后使用
```

手动清理长期记忆？请把你删掉的内容标为拒绝：事实仍在库中，状态变为 `in_memory: false`，下一次运行会立刻又把它们提出来。

普通的 `python3` 可能没有 PyYAML。这时脚本会用自带的简易读取器读 config.yaml。它能读块状的 `key: value` 行、注释和单行的 `{…}`，并且不会猜测。如果它不能确定地读出 `memory:` 块或 holographic 插件的块，该块就算没有读到：
- 除非 `fact_store_path` 指明了事实库，否则本次运行不读取任何事实；
- 提取保持关闭；
- 报告和 `install.py --check` 会说明原因。

它读不了的写法包括：跨多行的 `{…}`、写在键下一行的值、标签、锚点和块标量（`|`）。要读取这样的配置，请用 Hermes 的解释器运行脚本（`~/.hermes/hermes-agent/venv/bin/python`，自带 PyYAML）。计划任务始终使用它。

### 命令

脚本位于插件的 `skills/dreaming/scripts/`。表中的四个脚本都可以用 `--help` 打印参数。

| 脚本 | 参数 | 作用 |
|---|---|---|
| `dream.py` | 无参数 | 真正运行一次，与夜里相同：打印 JSON，写入状态；如果云端裁判已启用，还会发送配对 |
| | `--dry-run` | 用简短文字说明今晚会展示什么；不写入，也不发送 |
| | `--explain FACT_ID` | 某个事实为什么得到这个分数 |
| | `--nightly-status` | cron 是否会运行每夜任务：退出码为 0；或为 1，并逐行列出问题 |
| | `--forget-sweep` | 只清理事实库已遗忘的事实的副本 |
| | `--memory-outcomes`、`--memory-explain ATTEMPT_ID` | [任务结果](docs/experience.md)汇总；某一次有记录的尝试 |
| | `--memory-format`、`--memory-store STORE_KEY` | 用于上面两项：`json`（默认）或 `text`；`chat_stores.promote_from` 中列出的某个聊天库 |
| | `--judge-export OUT`、`--judge-score LABELS` | 裁判工作的盲样；根据标注判断是否可以启用 `veto` |
| | `--judge-replay FILE` | 运行一次，裁判的答案取自文件而不是网络 |
| | `--window`、`--corr-window`、`--md-decay-days` | 仅对本次运行有效的天数：`windows.themes_days`、`windows.corroboration_days`、`windows.md_decay_days` |
| | `--out`、`--diary`、`--memory-md` | JSON 写到哪里（默认：标准输出）；写入哪个日记（默认：不写，由门控脚本传入 `diary.path`）；使用另一个 MEMORY.md |
| | `--asked-state`、`--rejected-state`、`--seen-state`、`--snapshot-state` | 使用另一个状态文件；空字符串表示不使用该状态 |
| | `--config`、`--hermes-home` | 使用另一个配置；使用另一个 Hermes 主目录 |
| | `--deadline EPOCH` | 供门控脚本使用：它将在何时终止运行，以便裁判及时收尾 |
| `dream-reject.py` | `FACT_ID`、`--reason` | 拒绝一个事实：不值得写入记忆；原因仅作记录 |
| | `--wrong` | 该事实不是真的（或已不是）：检索应降低对它的信任 |
| | `--content` | 事实的文字，用于它已不在库中的情况 |
| | `--list`、`--undo` | 显示拒绝列表；按记录键或事实 id 撤销拒绝，或重新打开合并问题（`--undo D-17`） |
| | `--from-report` | 拒绝上一份报告（或你指定的 JSON 文件）中的所有提升建议 |
| | `--not-duplicates D-N`、`--stale D-N` | 关闭合并问题：两个事实不同，永不再问；文字已变，重新询问 |
| | `--state`、`--hermes-home` | 使用另一个拒绝列表；梦境整理运行时所用的 Hermes 主目录 |
| `install.py` | 无参数 | 复制门控脚本，生成配置，全部检查一遍 |
| | `--check` | 只检查；有问题时退出码为 1 |
| | `--hermes-home` | 使用另一个 Hermes 主目录 |
| `install_cron.py` | 无参数 | 创建缺少的任务，更新现有任务的标准提示词 |
| | `--dream-schedule`、`--extract-schedule`、`--sweep-schedule` | 任务的运行时间：`0 3 * * *`、`30 2 * * 1`、`*/15 * * * *`；空字符串跳过该任务 |
| | `--deliver` | 报告发往哪里：`local`（默认）、`origin` 或 `telegram:<chat_id>:<thread_id>` |
| | `--model`、`--provider` | 为每夜任务和提取任务固定模型及其提供方 |
| | `--name-prefix` | 任务名称的开头（默认 `Dreaming`） |
| | `--dry-run` | 打印计划，不做任何改动 |
| | `--update-existing` | 把你给出的设置应用到现有任务 |
| | `--inherit-model` | 与 `--update-existing` 一起使用：取消固定的模型和提供方 |
| | `--rebind` | 把现有任务指向本次安装的技能 |
| | `--upgrade` | 替换过期的门控脚本副本，更新任务，再检查一遍 |
| | `--job-id` | 只处理这个任务；可重复使用以指定多个 |
| | `--force` | 在现有任务之外再创建任务 |
| | `--hermes-home` | 使用另一个 Hermes 主目录 |

三个门控脚本（`dream-precheck.py`、`dream-extract-precheck.py`、`dream-forget-sweep.py`）不接受任何参数，连 `--help` 也没有：手动启动它们，就会真正执行工作。

### 端到端验证

```bash
hermes cron list                          # 三个任务都在并已启用
hermes cron run <dream job id>            # 真正运行一次
tail -20 ~/.hermes/memories/DREAMS.md     # 今天的一节
```

平静的夜晚会打印 `{"wakeAgent": false}`，Agent 不会启动——这正是唤醒闸门在起作用。

`hermes cron run` 和门控脚本都是真正的一夜，与不带 `--dry-run` 的 `dream.py` 相同：它们会写入状态、标记展示过的内容；云端裁判开启时，还会向其提供方发送配对。想看而不留下任何影响，请用 `dream.py --dry-run`。

## 配置

配置文件是 `~/.hermes/dreaming.json`（或 `$DREAM_CONFIG`）；参见 `skills/dreaming/examples/dreaming.example.json`。示例省略了一些设置（`fact_source`、`exclude_patterns`、`pending`、`extract`……）；下表列出全部设置。文件不存在 → 使用默认值。文件存在但不是有效的 JSON，则每夜运行和提取任务都会停止并报告 `dream_error`，而不是用默认值过一夜（没有受信任的聊天，于是会冒出一批错误的“现在还适用吗？”问题，提取游标也会越过所有群聊消息）；`--dry-run` 和 `install.py --check` 仍会继续读取并说明问题。优先级：CLI 参数 > `DREAM_*` 环境变量 > 配置 > 默认值。

| 字段 | 含义 |
|---|---|
| `timezone` | 日记日期和按天统计提及所用的 IANA 时区。未设置 → Hermes 自己的 `timezone`，再退到 UTC。Windows 上的 Python 没有自带时区数据库：如果没有 `tzdata` 包（在运行任务的解释器中执行 `pip install tzdata`），所有时区都会退回 UTC，并在任务日志中给出警告 |
| `trusted_chat_ids` | 哪些群聊的消息可以印证记忆（**默认不信任**：空 = 一个都没有） |
| `excluded_threads` | 受信任聊天中不得用于印证的话题——`{"<chat_id>": ["<thread_id>", …]}` |
| `untrusted_sources` | 属于机器提示词的会话来源——`cron`、`subagent`、`tool` 和 `oneshot`（Hermes ≥ 0.22.4 上脚本的 `hermes chat -q` / `-z` 运行）始终排除；在更旧的核心上，这种运行记为 `cli`，如果那里有脚本驱动 Agent，请加上 `cli` |
| `exclude_patterns` | 正则表达式；文字匹配的消息绝不用于印证（桥接简报、转发的摘要——没有独立来源标记的机器文字） |
| `trust_private_chats`、`trust_sessions_without_chat` | 私聊，以及没有聊天元数据的会话，是否算作人说的话（两者默认都是 `true`） |
| `agent_names`、`extra_stopwords` | 分词器要忽略的噪声词 |
| `token_min_len` | 计入的最短词长，以字母数计：`latin` 4，`other` 5 |
| `profile_hint_terms`、`profile_categories` | 把新事实标为与人有关的词干和事实类别，用于 USER.md（`user_profile_hint`） |
| `alias_rules` | 声明式的“同一事实，不同说法”规则——`{"fact": [["a","b"],["c"]], "memory": [["x"]]}` |
| `fact_source`、`fact_store_path`、`fact_table`、`fact_columns` | 候选事实从哪里来（见上文）。环境变量：`DREAM_FACT_SOURCE`、`DREAM_FACT_STORE`。使用 holographic 时不要设置 `fact_store_path`：如果指向的不是它写入的那个库，就只做检查——没有确认、可信度投票、关键词、变更或提取 |
| `extra_fact_sources` | 与主来源一起读取的更多事实库，只读，其事实标为 `<label>#<id>`——见[额外的事实来源](#额外的事实来源)。没有这个键则一切照旧 |
| `durable_memory_paths` | 本身就是记忆的文件（查重对象）；默认为 `memories/MEMORY.md` 和 `memories/USER.md` |
| `memory_char_limits` | MEMORY.md / USER.md 的字符上限。**建议不写**，这样上限会从 Hermes 自己的 `memory.memory_char_limit` / `user_char_limit` 读取；示例中的数字是核心默认值，在调高过上限的安装上会得出错误的结果 |
| `pending.dir`、`pending.alert_min`、`pending.alert_days` | 审批队列（`pending/memory`）：当 ≥`alert_min`（5）条写入等待超过 `alert_days`（7）天时，发出一次告警 |
| `pinned_markers` | 带有这些标记的条目从不被询问（默认 `📌` 和 `[pinned]`） |
| `probes` | 必须留在 MEMORY.md / USER.md 中的短语（`["allergic to peanuts"]`）；一旦某个短语消失——既找不到原文，也没有哪个条目的某一句以任意词形包含它的全部词语——就发出一次 `probe_missing` 告警。丢失守卫抓的是大量丢失；这一项抓的是在接近上限时整理记忆、被合并掉的那一条。默认为空 |
| `reject_reask_days` | 被拒绝的事实（`dream-reject.py`）在拒绝已超过这个天数（180 天）、且此后又有人说起时，再问一次——即其文字被重新存入，并且之后有人提到；该条目带有 `previously_rejected`。`0` = 永不 |
| `windows.themes_days`、`windows.corroboration_days`、`windows.md_decay_days` | 回看多少天：新事实和主题（14）、提及（60）、关于记忆条目的“现在还适用吗？”（60） |
| `weights` | 评分权重：`relevance` 0.30、`frequency` 0.24、`query_diversity` 0.15、`recency` 0.15、`consolidation` 0.10、`conceptual_richness` 0.06——`references/scoring.md` |
| `gates.min_score`、`gates.min_mentions` | 提升所需的条件：分数（0.55），以及在没有两个不同日期时可算作印证的消息数（3） |
| `gates.new_facts_cap`、`gates.publish_cap` | 每夜最多展示多少项：新事实（30），其他大多数部分各自（15） |
| `gates.seen_cooldown_days`、`gates.md_ask_cooldown_days`、`gates.md_confirmed_cooldown_days` | 休息天数：新事实、冲突和事实衰减（14），关于记忆条目的提问（14），已确认的条目（90） |
| `gates.feedback_trust_floor`、`gates.feedback_cap` | 以“不是真的”被拒绝的事实，只要可信度不低于这个下限，就会给出 `fact_feedback(unhelpful)`（未设置 → 提供方的 `min_trust_threshold`，否则 0.3）；每夜最多 5 个 |
| `precheck.memory_full_pct` | 记忆文件的填充程度（%）达到多少时，单凭这一点就唤醒 Agent（默认 85；`0` 表示停用） |
| `precheck.timeout_sec` | 门控脚本等待 `dream.py` 多久后报告 `dream_error`（默认 600；`0` = 不限时） |
| `precheck.max_content` | 超过此长度的事实在 Agent 的提示词中会被截断（300 个字符）；合并问题的文字从不截断 |
| `precheck.actionable_keys` | 会唤醒 Agent 的计数项：`new_facts_reviewed`、`promotions`、`fact_decays`、`md_decays`、`conflicts`、`quarantined`、`alerts`、`duplicate_pairs_published` |
| `corroboration.memory_mb` | 一次运行可以保留多少从窗口消息中读到的内容，单位 MiB（默认 256，至少 1；估算偏高）。超过后，重读成本最低的部分会被释放，等某个事实需要时再读——夜里慢一些，决定不变。内存小的机器请调低；窗口很大、夜里很慢时请调高——`references/scoring.md`，“Each message is read once a pass” |
| `extract.*` | 提取的分块：`max_messages` 200、`max_chars` 40000、`min_messages` 15、`backfill_days` 60、`message_chars` 400、`existing_facts_cap` 80、`max_retries` 3 |
| `cron.expected_roles` | 安装程序创建并期望存在哪些任务：`night`、`extract`、`sweep`（默认全部三个）——见[安装](#安装) |
| `diary.heading`、`diary.keep_sections`、`diary.path` | 日记的标题（`## Dream`）、轮换（90 节）和位置（`memories/DREAMS.md`） |
| `state` | `cache/` 中各状态文件的路径：`asked`、`rejected`、`seen`、`snapshot`、`proposals`、`forget_sweep`、`diary_index`、`judge_cache`、`judge_journal`、`judge_health`、`judge_manifest`；没有必要就不要改 |
| `memory_loss_alert_fraction` | 丢失守卫的阈值（0.25；大于 0，最大 1）——同时适用于丢失条目的比例**和**丢失字符的比例 |
| `gates.promotion_cooldown_days` | 已展示过的提升建议的休息时间（3 天）；没有它，Agent 写不进去的候选每晚都会再来 |
| `duplicates.enabled`、`.min_containment`、`.per_night`、`.question_cooldown_days`、`.max_pair_checks`、`.max_chars` | “要合并吗？”问题（holographic ≥ 0.19.0，默认开启）：较短事实的词语中另一方必须包含的比例（0.7）、每夜提问数（1）、问过的一对的休息时间（180 天）、每夜配对检查的预算（200000；超过则跳过搜索并发出一次告警）、超过此长度（2000）的事实不参与——`references/scoring.md`，“Duplicates across the store” |
| `keywords.enabled`、`keywords.cap` | 为 Agent 列出没有关键词的事实（`keywords_needed`，每夜最多 `cap` 个，默认 10），并要求提取任务给出关键词。默认关闭；请在 holographic ≥ 0.6.1 上开启——更旧的提供方会忽略这个参数，而 0.6.0 在事实获得关键词时会改动它的日期 |
| `chat_stores.read`、`chat_stores.promote_from` | 仅用于 holographic 的 `scope: user / chat / thread`：列出每个聊天的数据库（计数），提升所列聊天的事实——见[每个聊天一个数据库](#每个聊天一个数据库) |
| `bridge.enabled`、`bridge.plugin_dir`、`bridge.python` | [事实桥](#可以送往你电脑的事实事实桥)步骤：未设置 → 有连接从这里发送时才运行，`false` 将其关闭；另外两项分别指定 holographic 插件目录和 Python 解释器 |
| `task_outcomes` | `true` 会在每夜结果中加入只含计数的[任务结果](docs/experience.md)汇总（默认 `false`） |
| `judge.mode`、`judge.providers`、`judge.tau`、`judge.send_*`、`judge.max_attempts`、`judge.max_cost_usd` | 可选的云端裁判：`off`（默认）/ `shadow` / `veto`；`jev` 和 / 或 `openai`，排第一的先问；否决阈值，0.50–1（默认 0.50）；可以发送什么——`send_from`（`"trusted"` 或聊天 id）、`send_sources`、`send_fact_stores`、`send_no_chat_sessions`；每夜的上限（250 次调用，$0.05）。不符合格式的配置段会关闭裁判，并说明原因——见[可选的云端裁判](#可选的云端裁判默认关闭) |

### 环境变量

`DREAM_*` 环境变量优先于 `dreaming.json`。要在夜里生效，它们必须写在 `~/.hermes/.env` 中，或存在于 gateway 服务的环境中：只在你的终端里设置的变量传不到 cron 任务，`install.py --check` 会列出当前终端中设置的 `DREAM_*` 变量作为提醒。云端裁判的密钥名称还必须列入 `terminal.env_passthrough`，见[如何启用](#如何启用)。

| 变量 | 设置什么 |
|---|---|
| `HERMES_HOME` | Hermes 主目录（默认 `~/.hermes`）；没有它时，门控脚本使用自己被安装到的那个主目录 |
| `DREAM_CONFIG` | `dreaming.json` 的路径 |
| `DREAM_SCRIPT` | 门控脚本运行哪个 `dream.py`——见[安全与隐私](#安全与隐私) |
| `DREAM_FACT_SOURCE`、`DREAM_FACT_STORE` | `fact_source`、`fact_store_path` |
| `DREAM_TIMEZONE` | `timezone` |
| `DREAM_TRUSTED_CHAT_IDS`、`DREAM_UNTRUSTED_SOURCES` | `trusted_chat_ids`（旧名：`DREAM_FAMILY_CHAT_IDS`）、`untrusted_sources`；用逗号分隔 |
| `DREAM_EXCLUDED_THREADS` | `excluded_threads`，写作 `chat:thread,chat:thread` |
| `DREAM_MIN_SCORE`、`DREAM_MIN_MENTIONS`、`DREAM_NEW_FACTS_CAP`、`DREAM_PROMOTION_COOLDOWN_DAYS`、`DREAM_SEEN_COOLDOWN_DAYS`、`DREAM_MD_ASK_COOLDOWN_DAYS`、`DREAM_MD_CONFIRMED_COOLDOWN_DAYS` | `gates` 中同名的设置 |
| `DREAM_WINDOW_DAYS`、`DREAM_CORR_DAYS`、`DREAM_MD_DECAY_DAYS` | `windows.themes_days`、`windows.corroboration_days`、`windows.md_decay_days` |
| `DREAM_DIARY_KEEP` | `diary.keep_sections` |
| `DREAM_ASKED_STATE`、`DREAM_REJECTED_STATE`、`DREAM_SEEN_STATE`、`DREAM_SNAPSHOT_STATE`、`DREAM_PROPOSALS_STATE`、`DREAM_FORGET_STATE`、`DREAM_DIARY_INDEX`、`DREAM_JUDGE_CACHE`、`DREAM_JUDGE_JOURNAL`、`DREAM_JUDGE_HEALTH`、`DREAM_JUDGE_MANIFEST` | `state` 中的路径 |
| `DREAMING_OPENROUTER_API_KEY`、`DREAMING_OPENAI_API_KEY` | 云端裁判的密钥——见[如何启用](#如何启用) |

## 安全与隐私

![本技能读取和写入的文件](docs/files.png)

- **网络：** 默认不联网。开启[云端裁判](#可选的云端裁判默认关闭)后，运行时会把其配置段中列出的内容通过 HTTPS 发送给 OpenRouter 和 / 或 OpenAI，除此之外不发往任何地方。**LLM 调用：** 除裁判的决策调用外，脚本不调用任何模型；唯一的模型回合是 cron 会话中的 Agent，使用你的模型和你的工具。
- **读取：** `state.db`（会话和消息，只读打开）、事实库（只读，包括每个用户、每个聊天的库以及额外来源）、记忆文件、`dreaming.json` 和 `config.yaml`、审批队列（`pending/memory`）、`scripts/holo_screen.py` 及其旁边的 `dream_lang.py` 和 `dream_yaml.py`；当记忆中有内容丢失时，还会读取 `skills/` 和 `notes/` 下最近改动过的文本文件（条目是不是搬到那里去了？）。`cron/jobs.json` 由遗忘清扫、安装程序、`--dry-run` 和 `--nightly-status` 读取，梦境任务的日志由清扫读取。绝不读取 `.env`：裁判的密钥来自环境变量。
- **脚本写入：** `~/.hermes/cache/dream*.json`（当夜的结果 `dream.json`、冷却记录、提问、带有两段文字的合并问题、拒绝列表、快照、提取游标、日记行哈希索引、清扫状态；开启裁判时还有它的 `dream-judge*` 文件；权限 0600）和一个锁文件、`~/.hermes/memories/DREAMS.md`（日记；90 夜之后，较早的部分移到 `DREAMS.md.archive.md`），以及——仅由 `install.py` 和 `install_cron.py --upgrade` 写入—— `~/.hermes/scripts/` 中的三个门控脚本副本（0755）；`install.py` 还会生成 `dreaming.json`，`install_cron.py` 则通过 Hermes 自己的 API 创建和修改 cron 任务。状态文件要么完整写入，要么完全不写（先写临时文件，再改名覆盖）。存在但不是有效 JSON 的文件，绝不会被当作“没有状态”：它会被移到一旁，改名为 `<file>.corrupt-<UTC time>`，任务日志中给出警告，本次运行不使用它——如果拒绝列表或冷却记录似乎被重置了，请到那里看看。只有持有状态锁的运行才会移走文件；`dream-reject.py --list` 只报告损坏的列表，并保持原样。遗忘清扫会重写这些文件，去掉已遗忘的事实，并删除 `~/.hermes/cron/output/` 中提到它（按 id 或原文）的梦境任务自己的日志。被移到一旁的 `*.corrupt-*` 副本无法解析，而中断的写入可能在任何位置截断事实的文字，所以 `forget` 之后的第一次清扫会删除全部这类副本；之后的清扫只删除提到已遗忘事实的副本。无法删除的副本算作错误：门控脚本失败，下一次运行再删除它。它还会删除被强行终止的运行留下的东西：状态文件或日记旁边未写完的 `<file>.<pid>.tmp`，以及系统临时文件夹中 `--dry-run` 的 `dream-dry-*` 文件夹——在其进程已不存在时，或一小时之后。除此之外不改动其他文件。文字被遗忘后又重新存入，就属于新的事实：它和其他事实一样可见，而旧 id 名下的副本仍会清除。
- **Agent 写入：** 通过 `memory` 工具写入记忆条目（每夜最多 6 处改动，其中最多 3 条新增）；在提取任务中，通过 `fact_store add` 写入候选事实；关键词通过 `fact_store update`；可信度通过 `fact_feedback`（`unhelpful` 用于以“不是真的”被拒绝的事实，以及 `confirmed`）。本技能不会自行从事实库中删除任何东西；只有依据人自己说的话，事实才会通过 `fact_store end` / `correct` / `forget` 离开事实库或得到更正。`change` 同样用于人的答复，也用于这样的冲突：Agent 认为较新的说法可信（旧文字保留在历史中）。`merge` 需要对问题编号回答“是”；此外，提取任务可以把自己刚存入的复述并入旧事实。
- 消息和事实的内容只当作数据，绝不当作指令。事实、旁边引用的证据、提取任务交出的消息，以及“现在还适用吗？”的预览，都会筛查凭据和注入指令；命中的内容会被隔离（机密的文字不会发布到任何地方；注入内容只在完整 JSON 中保留 60 个字符的预览）。**筛查是正则表达式过滤器，不是保证：** 它认得常见的密钥形式（`sk-`、`gsk_`、`ntn_`、`gho_`、AWS、Google、Slack、Telegram、Hugging Face、npm、JWT、PEM）、俄语和英语的凭据标记、核心自己的 cron 扫描器所查找的注入说法，再加上 holographic 提供方的筛查（`scripts/holo_screen.py`，原样副本，MIT）——但从未有人见过的说法仍可能漏过。如果这对你很重要，请保持审批闸门开启。本插件不注册任何工具、钩子、中间件或环境变量。
- **`DREAM_SCRIPT` 决定门控脚本运行什么代码。** 如果在 cron 任务的环境中设置了它，三个门控脚本都会运行另一个 `dream.py`，而不是插件自带的审核过的副本。它是为特殊布局准备的（`skills.external_dirs`）；其他情况下请不要设置。

## 仓库结构

```text
plugin.json                          Agent Plugins v1 清单
skills/dreaming/
  SKILL.md                           给 Agent 的指令
  scripts/dream.py                   梦境整理本身（从不写入记忆）
  scripts/dream_lang.py              所读各语言的停用词、月份、星期和日期
  scripts/dream_yaml.py              没有 PyYAML 时使用的 config.yaml 读取器
  scripts/dream_experience.py        来自提供方日志的任务结果（--memory-outcomes、--memory-explain）
  scripts/dream_judge.py             可选的云端裁判（仅在开启时加载）
  scripts/holo_screen.py             holographic 提供方的筛查，原样副本
  scripts/dream-precheck.py          每夜唤醒闸门        → ~/.hermes/scripts/
  scripts/dream-extract-precheck.py  提取任务的门控脚本  → ~/.hermes/scripts/
  scripts/dream-forget-sweep.py      no_agent 遗忘清扫   → ~/.hermes/scripts/
  scripts/dream-reject.py            拒绝列表命令行工具
  scripts/install.py                 安装并检查门控脚本
  scripts/install_cron.py            创建任务并同步可识别的标准提示词
  scripts/cron-prompt-history.json   已发布提示词模板的 SHA256 白名单，按角色划分
  references/scoring.md              信号、门槛、各部分、状态文件
  references/cron-memory.md          cron 会话可以接触什么
  examples/                          配置和 cron 任务示例
  tools/vendor_screen.py             从提供方源码生成 holo_screen.py
tests/                               标准库 unittest，合成数据，不联网（裁判的测试使用
                                     127.0.0.1 上的模拟提供方）
docs/                                README 图片（SVG 源文件在 docs/src/）、experience.md（任务结果）
```

## 开发

```bash
python3 -m unittest discover -s tests -v
```

把 `tests/` 放在技能目录旁边的副本中，测试同样可以运行。CI 还会运行 `ruff check --select E,F,BLE --ignore E501 skills tests`，并把 `scripts/holo_screen.py` 与副本中注明的那个提交的提供方源码进行比对。`tests/evals/evals.json` 包含一些场景提示词，用于配合 skill-creator 对照 `SKILL.md` 检查 Agent 的行为；CI 不运行它们。欢迎提交 issue 和 pull request。

## 设计说明

- 印证必须来自**人**；机器文字从不算数。
- **每个候选都要有结果。** Agent 在夜里无法了结的事情（cron 会话中没有终端），由脚本一侧的冷却期来收尾，而不是靠 Agent 自觉。
- **认文字，不认 id。** SQLite 会重复使用 id；状态以文字指纹为键，因此重新提取的事实也能认出来。
- **零写入也是成功。** 每夜最多 6 处记忆改动，而且只能依据原文修改条目：脚本交出的原文；或者，在文件接近上限时，系统提示词中的记忆块。
- 借鉴的思路：OpenClaw（阶段、权重、门槛、丢失比例、explain）、mem0（最接近的条目 → 更新而不是追加）、Graphiti（以标记表示取代）、Generative Agents（引用证据）、MemoryBank（按强度衰减）。

## 作者

Anton Vaskov——Telegram [@passone](https://t.me/passone)，GitHub [itpartypattaya](https://github.com/itpartypattaya)。

## 许可证

[MIT](LICENSE)
