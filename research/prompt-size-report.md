# Should delegate-kit's prompts be smaller? (frontier vs open-weight)

*Investigation, 2026-12-14. Read time is about 5 minutes. Sources are at the bottom.*

## The short answer

- **Frontier models (Claude 4.5+, GPT-5.x, Gemini 3): yes, trim.** The evidence is consistent. Longer prompts and more rules cost quality on every model tested. Current Claude models also *overreact* to shouted rules (MUST / NEVER / CRITICAL). Our prompts are long and use a lot of hard-rule language.
- **Open-weight models (Qwen, DeepSeek, Llama, GLM…): don't assume more words help.** They follow *fewer* simultaneous rules than frontier models. On the IFScale test with 500 rules, Qwen3-235B scored 21% and Llama-4-Scout 7%, against about 63–69% for o3 and Gemini 2.5 Pro. They also break down sooner as context grows. What plausibly helps them is **structure**: a fixed output template, one short example, a numbered procedure, constrained/JSON output, and rules enforced by tools instead of prose. That is more structure, not more text. I found **no study** showing that long, heavily constrained prompts make open models more aligned.
- **So the direction is the same for both: make the prompts shorter and more structured.** Open models also benefit from an optional scaffold add-on (templates + an example). Frontier models don't need it.

## What the research says

| Finding | Applies to | Source |
|---|---|---|
| Every model tested gets worse as input grows, even on trivial tasks. A focused ~300-token prompt beat the full ~113k one for every model. | All (Claude, GPT, Gemini, Qwen3) | Chroma "Context Rot" 2025 |
| Length alone hurts (−14% to −85%), even when the extra tokens are blank. | All | Du et al., EMNLP 2025 |
| Rule-following falls as rules pile up. Frontier models hold steady, then drop. Small and open models collapse early. Rules near the end are dropped more often (primacy bias). | Open models are worse | IFScale, NeurIPS 2025 |
| In real agent prompts (avg. 1.7k words, ~12 constraints), the best model fully follows fewer than 30% of them. | All | AgentIF 2025 (Tsinghua/Zhipu) |
| AGENTS.md / CLAUDE.md files give roughly **no significant gain**, cost **+20%**, and LLM-written ones slightly hurt. The authors recommend minimal files with only non-obvious info. | Claude Code, Codex, **Qwen Code** | Gloaguen et al., Feb 2026 |
| "CRITICAL: You MUST…" now causes over-triggering. Write "Use X when…" instead. | Claude 4.5+ | Anthropic prompting docs |
| Contradictory instructions reduce quality and waste reasoning tokens. | GPT-5 | OpenAI GPT-5 cookbook |
| Formatting alone can swing accuracy by up to 76 points, and the best format differs per model. | Mostly small/open models | Sclar et al., ICLR 2024 |
| Open models' real usable context is often below the advertised figure. 4-bit quantization costs up to ~23% at long context (model-dependent). | Open models, self-hosted | RULER; Mekala et al. 2025 |

**Caveat:** nobody has published a head-to-head test of *one coding-agent prompt at several lengths* across open and closed models. The open-model advice above is inferred from the studies in the table, not measured directly.

## What our kit carries today

| Prompt | Words | Hard-rule words* per 1k |
|---|---|---|
| `skills/subagents/SKILL.md` | 7,118 | 15 |
| `templates/agents/director.md` | 3,590 | 15 |
| `bug-hunter.md` | 1,798 | 24 |
| `executer.md` | 1,571 | 21 |
| `commands/setup.md` / `director.md` | ~1,450 each | 10–14 |
| `partitioner`, `simple-tasks`, `researcher` | 1,100–1,230 | 18–25 |
| `thinker`, `super-thinker` | ~500 | 24–26 |

\* never / must / always / only / exactly / do not.

- **Loaded in every session:** the 8 agent descriptions (56–102 words each) plus the skill description (~250 words). That is about 930 words. This text is small next to the harness's own prompt, but it is paid on every turn, so it is cheap to fix.
- **Loaded per agent:** its body is added on top of Claude Code's own large system prompt. The director (3.6k words) and SKILL.md (7.1k words) are the heavy ones.
- **The kit is Claude-only today.** Models are pinned in frontmatter, and nothing is wired for open models.

## Concrete cleanup targets (biggest wins first)

1. **Stop restating what hooks already enforce.** `git_guard.py` blocks those git commands, and the meter blocks tools at the size limit. The executer, simple-tasks and SKILL prompts still list every blocked command and every allowed command. Keep one line, for example "a hook blocks destructive git; if it denies you, report back". This is also the approach that works best for open models: enforce with tools, not words.
2. **Remove text aimed at humans, not the model.** Delete the "Model note" paragraphs in director, executer and super-thinker, and the cost-rationale asides. Put them in the README or in a compose.py comment.
3. **Remove duplicates.** SKILL.md re-describes every agent and repeats fleet rules that live in `director.md`. In executer, "Hard constraints" and "Scope hygiene" say "stay in your files" twice. Say each rule once, in one place.
4. **Calm the language.** Lower the density of bold text and NEVER/MUST. Keep hard wording only for the few rules that truly are hard: no fabricated success, no push, stay in assigned files. Anthropic says shouted rules now cause overreach on Claude.
5. **Shorten the descriptions.** Use 1–2 sentences each, saying "use for X, not Y". The long roster in the skill description can go.
6. **Put the important rules first.** Primacy bias is real. Each agent's top 3 rules should be in the first ~10 lines, and the reporting format should be a short template, not prose.
7. **Split SKILL.md.** Keep a short core of about 1.5k words: the roster table and how to pick an agent. Move pipelining, partitioning and verification detail into reference files that are read only when needed.

A realistic target is **about 40–50% fewer words** with no rule dropped. Most of the cut is repetition, prose already enforced by hooks, and human-facing notes.

## For your open-model projects

- Use the same lean core prompts. Then add an **optional "scaffold" fragment** per agent through `compose.py`'s existing fragment marker. It would contain a numbered procedure, a fill-in report template, one worked example, and JSON output where a script consumes it. Turn it on only when the agent runs on an open model.
- Test each model separately. The best prompt format does not transfer between models.
- Self-hosted: keep total context well under the model's *effective* (RULER) length, and avoid 4-bit KV-cache quantization on long agent runs.

## How to verify, not guess

`bin/bench.py` already measures cost per agent from transcripts. For a fair A/B, run the same 5–10 objectives with the current prompts and with trimmed ones, on Claude and on one open model. Compare cost, tool calls and pass/fail of the work. That gives you the head-to-head number the literature is missing.

## Sources

- Context Rot: https://www.trychroma.com/research/context-rot
- Context length alone hurts: https://arxiv.org/abs/2510.05381
- IFScale: https://arxiv.org/abs/2507.11538
- AgentIF: https://arxiv.org/abs/2505.16944
- Evaluating AGENTS.md: https://arxiv.org/abs/2602.11988 (check the latest version; the wording changed between versions)
- Anthropic prompting best practices: https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/claude-prompting-best-practices
- Anthropic, context engineering for agents: https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents
- OpenAI GPT-5 prompt-optimization cookbook: https://developers.openai.com/cookbook/examples/gpt-5/prompt-optimization-cookbook
- Prompt-format sensitivity (Sclar et al.): https://arxiv.org/abs/2310.11324
- RULER: https://github.com/nvidia/RULER
- Quantization and long context: https://arxiv.org/abs/2505.20276
- mini-SWE-agent (a ~100-line scaffold that is competitive; self-reported): https://github.com/SWE-agent/mini-swe-agent
