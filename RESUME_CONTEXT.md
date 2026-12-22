# RESUME_CONTEXT.md — Plan-and-Execute Agent (`plan-execute-agent-scaffold`)

## A. Project Identity
- **Project Title:** Plan-and-Execute Agent (`PLAN-EXECUTE-AGENT`)
- **One-Line Description:** A stateful LangGraph Plan-and-Execute agent with dynamic Python tool synthesis, subprocess sandboxing, Human-in-the-Loop (HITL) approval gates, vision-based browser automation, a three-arm ablation harness against a ReAct baseline — plus a standalone macOS desktop computer-use agent (`src/desktop/`) with fail-closed safety gates and a metrics-emitting eval harness.
- **Project Category:** Agentic AI / Autonomous Systems / Full-Stack AI Engineering
- **Problem Domain:** Multi-step autonomous task execution, dynamic tool creation, safe code execution, reproducible agent architecture benchmarking, and safe autonomous GUI control.
- **Development Timeline:** 2026-07-08 to 2026-12-22 (verified via `git log --reverse` and `git log -1`, 318 commits).
- **Individual Role & Responsibilities:** Sole author and architect (`Akshat rai`, 318/318 commits in `git shortlog -sn`). Designed and implemented the LangGraph state machine, custom state reducers, dynamic tool synthesis pipeline, subprocess sandbox with network guards, HITL interrupt gates, FastAPI + WebSocket backend, React Chat/Debugger UI, 3-arm evaluation harness, and the macOS desktop agent (planner/decider loop, AX-driven element resolution, CGEvent executor, approval/refocus safety layer, replay-based eval suite).
- **Team vs. Individual Contributions:** 100% individual contribution (318 commits by `Akshat rai`).
- **Repository & Deployment Links:** `https://github.com/Akshat-Rai0/PLAN-EXECUTE-AGENT`; local FastAPI + React deployment via `start.sh`; desktop agent runs as `python -m src.desktop.main`.
- **Current Development Status:** Functional application / Research & Engineering Prototype (Phases 0–9 marked complete in `README.md`; desktop agent merged to `main` with all P1–P4 safety/parity fixes; full 28-goal 3-arm ablation run pending per `README.md`).
- **Intended Users:** AI/ML engineers, agent researchers comparing Plan-and-Execute vs. ReAct architectures, and developers running controlled multi-step automation workflows.

---

## B. Problem → Solution → Impact
- **Problem:** Conventional single-loop ReAct agents suffer from context bloat, lack structured replanning on step failure, cannot synthesize missing reusable tools at runtime, and execute generated code without resource or network isolation.
- **Technical Challenges:**
  1. Preserving completed work while rewriting remaining subtasks during adaptive replanning without infinite replan loops.
  2. Safely executing LLM-generated Python code and shell commands on a host machine.
  3. Pausing and resuming graph execution cleanly for Human-in-the-Loop (HITL) approval of high-risk operations.
  4. Fairly benchmarking ReAct vs. Plan-and-Execute (with and without synthesis) under identical goals and LLM-as-judge grading.
- **Solution Built:**
  - A 19-node LangGraph state machine (`src/agents/plan_execute/graph.py:189`) with Pydantic `Plan`/`Step` schemas (`src/agents/plan_execute/state.py:20-38`), bounded adaptive replanning (`MAX_REPLAN=8`), novelty detection (`check_new_info_node` in `nodes/replan.py`), and custom state reducers (`state.py:40-125`).
  - A 2-step dynamic tool synthesizer (`src/synthesis/` and `nodes/synthesis.py`) that declares schemas, generates Python code, validates in a subprocess sandbox, and caches tools in a registry.
  - A subprocess sandbox (`src/sandbox/runner.py`, `network_guard.py`, `shell_runner.py`) with timeout, memory limits (`RLIMIT_AS`), `rm` blocking, and `sitecustomize.py` DNS/socket allowlisting.
  - A dual-mode React + FastAPI WebSocket UI (`frontend/src/App.tsx`, `src/api/main.py`) with inline HITL approval and step-by-step replay debugging.
- **Measurable Impact:**
  - Verified 6,458+ LOC across core agent, sandbox, and evaluation modules (`src/agents/plan_execute/`, `src/sandbox/`, `src/eval/`).
  - 409 automated tests across the repo (`tests/test_desktop.py` alone: 153), plus a 9-case desktop eval suite with 4 adversarial safety cases (`tests/fixtures/desktop/suite.jsonl`).
  - 28-goal golden dataset across 5 categories (`src/eval/golden_dataset.py`) with partial 3-arm ablation reports (`eval_results/ablation_report_20260806-060511.md`: 1-goal run showed `plan_execute_full` completed in 65.2s vs. `react` at 221.2s, 3.0 vs 4.0 steps).

---

## C. Complete Technology Stack
| Category | Technology | Actual Usage | Evidence |
|---|---|---|---|
| Programming Language | Python 3.x | Core agent, sandbox, FastAPI backend, eval harness | `src/agents/plan_execute/graph.py`, `requirements.txt` |
| Programming Language | TypeScript / React | Dual-mode Chat & Debugger frontend | `frontend/src/App.tsx`, `frontend/package.json` |
| Agent Framework | LangGraph (`langgraph>=0.2.0`) | 19-node stateful graph, conditional routing, SQLite checkpointing | `src/agents/plan_execute/graph.py:189`, `requirements.txt:1` |
| Agent Framework | LangChain Core / Provider SDKs | LLM abstraction across OpenRouter, Groq, Anthropic, Ollama | `src/agents/plan_execute/llm.py`, `requirements.txt:2-4,14-15` |
| Validation | Pydantic v2 (`pydantic>=2.7.0`) | `Step`, `Plan`, `StepStatus`, API request/response schemas | `src/agents/plan_execute/state.py:12-38` |
| Backend API | FastAPI + Uvicorn + WebSockets | REST + real-time WebSocket event streaming & HITL interrupts | `src/api/main.py`, `requirements.txt:6-7` |
| Persistence | SQLite (`langgraph-checkpoint-sqlite`) | Graph state checkpointing for interrupt/resume and run history | `requirements.txt:17`, `tests/test_sqlite_checkpointer.py` |
| Search & Web | Tavily (`tavily-python>=0.3.0`) | Web search with recency params and domain allowlisting | `src/agents/plan_execute/nodes/search.py`, `requirements.txt:12` |
| Browser Automation | `browser-use[core]>=0.5.0` | Vision-enabled Chromium automation via OpenRouter Gemma-4-26B | `src/tools/browser_use/`, `src/agents/plan_execute/nodes/browser.py` |
| Testing | `pytest`, `pytest-asyncio` | Unit, routing, sandbox, checkpointer, and e2e graph tests | `tests/`, `requirements.txt:9-10` |
| CI/CD | None | GitHub Actions workflow removed; verification is local `pytest -m "not live"` (fully stubbed, no macOS permissions needed) | `.github/workflows/` deleted |

---

## D. Architecture and System Design
- **Overall Architecture:** Stateful directed cyclic graph (LangGraph) orchestrated by a Python backend (`src/api/main.py` / `src/agents/plan_execute/main.py`), backed by SQLite checkpointing, a subprocess isolation layer (`src/sandbox/`), and a React/TypeScript WebSocket frontend (`frontend/`).
- **Major Components:**
  1. **Planner (`nodes/planning.py`):** Decomposes user goals into typed `Step` objects with `tool_hint` and date anchoring.
  2. **Executor (`nodes/executor.py`):** Picks the next `PENDING` step, builds cumulative context, and routes via `_route_to_tool` (`graph.py:27`).
  3. **Risk & HITL Gate (`nodes/human.py`, `graph.py:99`):** Routes high-risk tools (`shell_command`, `code_executor`, `write_file`, `delete_file`, `start_server`, `browser_use`, `synthesize_tool`) through `approval_node` interrupt before execution.
  4. **Tool Execution Layer (`nodes/search.py`, `code.py`, `tools_nodes.py`, `browser.py`, `synthesis.py`):** Executes fixed tools, sandboxed code/shell, browser automation, or 2-step dynamic tool synthesis.
  5. **Novelty & Replan Loop (`nodes/replan.py`):** `check_new_info_node` evaluates step output for failures or novel findings; `_route_after_check` (`graph.py:169`) triggers `replaner` (bounded by `MAX_REPLAN=8`) while preserving completed steps.
  6. **Subprocess Sandbox (`src/sandbox/`):** Enforces timeout (`SANDBOX_TIMEOUT_SECONDS=15`), memory (`RLIMIT_AS=256MB`, skipped on macOS), and DNS/socket allowlisting via `sitecustomize.py` (`network_guard.py`).

```mermaid
flowchart TD
    START --> plan_node --> executor_node
    executor_node -->|LOW-RISK| low_risk[tavily_search / reason / setup_workspace]
    executor_node -->|HIGH-RISK| approval_node
    executor_node -->|ALL DONE| synthesize_node --> END
    approval_node -->|Approved| high_risk[shell / code_executor / write_file / delete_file / start_server / browser_use / synthesize_tool]
    approval_node -->|Rejected| replaner
    low_risk --> check_new_info_node
    high_risk --> check_new_info_node
    check_new_info_node -->|Failed or Novel Info| replaner --> executor_node
    check_new_info_node -->|Succeeded| executor_node
```

---

## E. Individual Engineering Contributions
1. **Stateful LangGraph Plan-and-Execute Engine with Bounded Adaptive Replanning**
   - **Problem:** Linear planners fail when intermediate steps return unexpected errors or new facts; naive replanners overwrite completed steps or loop infinitely.
   - **Implementation:** Built 19-node graph (`src/agents/plan_execute/graph.py:189-318`) with custom reducers (`replace_plan`, `sum_replan_count`, `accumulate_context`, `replace_consecutive_identical_replans` in `state.py:40-125`), novelty detector (`check_new_info_node`), and `MAX_REPLAN=8` bound.
   - **Outcome:** Prevents infinite loops and preserves completed work; regression-tested against premature-synthesis and reducer accumulation bugs (`README.md:525-534`).
   - **X-Y-Z:** Engineered a 19-node LangGraph Plan-and-Execute state machine with bounded adaptive replanning (`MAX_REPLAN=8`) and SQLite checkpointing, validated across 409 automated tests, by implementing custom state reducers, novelty detection (`check_new_info_node`), and conditional edge routers (`src/agents/plan_execute/graph.py:17-189`).

2. **Two-Step Dynamic Python Tool Synthesis & Registry**
   - **Problem:** Fixed toolsets fail on bespoke data-processing or computational subtasks.
   - **Implementation:** Built `synthesize_tool_node` (`src/agents/plan_execute/nodes/synthesis.py`, `src/synthesis/`) using a 2-step flow (schema declaration → code generation → sandbox validation → registry caching for step reuse).
   - **X-Y-Z:** Implemented runtime 2-step Python tool synthesis with registry caching, reducing redundant codegen across multi-step tasks, by separating schema declaration from sandbox-validated code generation (`src/synthesis/`, `nodes/synthesis.py`).

3. **Subprocess Sandbox with Socket/DNS Network Guard**
   - **Problem:** Executing LLM-generated Python/shell code risks host filesystem damage, hangs, OOM, or unauthorized outbound network calls.
   - **Implementation:** `src/sandbox/runner.py` (261 lines), `network_guard.py` (136 lines), `shell_runner.py` (481 lines), `server_manager.py` (359 lines). Enforces timeouts, `RLIMIT_AS` (on Linux), blocks `rm` in shell in favor of `delete_file`, and injects `sitecustomize.py` socket/DNS allowlisting (`api.tavily.com`).
   - **X-Y-Z:** Hardened untrusted LLM code execution with timeout, memory, and outbound network controls, verified by 23 sandbox/network-guard tests (`test_sandbox_runner.py`, `test_sandbox_network_guard.py`), by building a subprocess runner with `sitecustomize.py` DNS allowlisting and command filtering (`src/sandbox/runner.py`, `network_guard.py`).

4. **Human-in-the-Loop (HITL) Risk-Gated Interrupts & Dual-Mode Web UI**
   - **Problem:** Autonomous agents performing file writes, shell commands, or browser actions need human oversight without losing execution state.
   - **Implementation:** Risk classifier routes 7 high-risk tools through `approval_node` (`nodes/human.py:1-364`) using LangGraph SQLite checkpointing, surfaced in a FastAPI + WebSocket + React UI (`frontend/src/components/ChatInterface.tsx`, `InterruptPrompt.tsx`, `PlaybackScrubber.tsx`).
   - **X-Y-Z:** Built a real-time WebSocket Chat and step-replay Debugger UI with inline HITL approval gates for 7 high-risk tool categories, enabling stateful pause/resume across restarts via LangGraph SQLite checkpointing (`nodes/human.py`, `frontend/src/App.tsx`).

5. **Three-Arm Controlled Ablation Harness & 28-Goal Golden Dataset**
   - **Problem:** Agent claims often lack controlled baselines comparing ReAct vs. Plan-and-Execute vs. Dynamic Synthesis.
   - **Implementation:** `src/eval/golden_dataset.py` (692 lines, 28 goals across 5 categories), `arm_runner.py` (313 lines), `judge.py` (164 lines), `run_ablation.py` (372 lines).
   - **X-Y-Z:** Designed a 3-arm evaluation harness and 28-goal benchmark suite (`forced_replan`, `new_information`, `straightforward`, `synthesis_required`, `browser_required`) with LLM-as-judge and exact-match cross-checking (`src/eval/golden_dataset.py`, `arm_runner.py`).

6. **macOS Desktop Computer-Use Agent with Fail-Closed Safety Layer**
   - **Problem:** Autonomous GUI agents can inject keystrokes/clicks into the wrong app — especially across macOS Spaces, approval prompts that steal focus, and Chromium apps that expose no web-content AX tree.
   - **Implementation:** `src/desktop/` (19 modules): vision planner/decider loop over screenshots + AX trees, CGEvent executor, shared key-combo parser (`keymap.py`), element-identity preconditions (`elements.py`), AX hit-test ownership verification via `AXUIElementGetPid`, post-approval refocus with Space-transition settle polling, host-terminal exclusion, replay-frame eval harness with scripted planner/decider fakes, and per-run metrics (latency p50/p95, model calls/task).
   - **Outcome:** 153 desktop tests, 9-case eval suite with 4/4 adversarial safety cases; fixed a live infinite-approval loop on multi-Space desktops verified against real Brave.
   - **X-Y-Z:** Built a fail-closed macOS desktop agent that executes natural-language GUI tasks via planner/decider LLM calls over live AX trees and screenshots, validated by 153 automated tests and a 9-case benchmark suite (4/4 adversarial safety cases), by implementing hit-test ownership verification, post-approval refocus with asynchronous Space-transition polling, and a replay-based deterministic eval harness (`src/desktop/`).

---

## F. Algorithms and Technical Concepts
- **Plan-and-Execute with Adaptive Replanning:** Decouples strategic planning (`plan_node`) from tactical execution (`executor_node`) and reactive recovery (`check_new_info_node` → `replaner`). Avoids ReAct's O(T²) full-history prompt growth on long horizons.
- **Custom State Reducers (`state.py:40-125`):** Deterministic merge functions (`replace_plan`, `sum_replan_count`, `accumulate_context`) prevent state corruption across parallel/cyclic LangGraph transitions.
- **Context Window Optimization:** Head+tail smart truncation and 12,000-character replan context bounding (`README.md:315-318`).
- **Process-Level Socket Interception (`network_guard.py`):** `sitecustomize.py` hooks Python socket/DNS resolution inside child processes to enforce `OUTBOUND_DOMAIN_ALLOWLIST`.

---

## G. Metrics and Benchmark Analysis
| Metric | Result | Baseline | Evaluation Setup | Measurement Method | Evidence | Confidence |
|---|---|---|---|---|---|---|
| Core codebase size | 6,458 LOC | N/A | `src/agents/plan_execute`, `src/sandbox`, `src/eval` | Line count (`wc -l`) | `src/` Python files | VERIFIED |
| Test suite size | 409 tests repo-wide (153 desktop) | N/A | `tests/` directory | `pytest -m "not live"` | `tests/test_desktop.py` + suite | VERIFIED |
| Golden dataset size | 28 goals (5 categories) | N/A | `forced_replan`, `new_information`, `straightforward`, `synthesis_required`, `browser_required` | Source inspection | `src/eval/golden_dataset.py` | VERIFIED |
| 1-Goal Ablation Wall-Clock | `plan_execute_full`: 65.2s (3.0 steps) | `react`: 221.2s (4.0 steps); `no_synthesis`: 116.6s (3.0 steps) | 1 goal of 28 (`20260806-060511`) | `run_ablation.py` | `eval_results/ablation_report_20260806-060511.md` | MEASURED (n=1 caveats apply) |
| Full 28-Goal 3-Arm Ablation | Pending | N/A | 28 goals × 3 arms | Not yet completed | `README.md` | UNVERIFIED |
| Desktop eval suite | 9/9 cases, safety 4/4 | N/A | Replay frames + scripted fakes, `suite.jsonl` | `eval_desktop.py` metrics report | `tests/fixtures/desktop/suite.jsonl` | VERIFIED |

*Caveat:* The `20260806-060511` ablation report covers only `n=1` goal of 28 and notes `plan_execute_no_synthesis` uses a runtime monkey-patch in `arm_runner.py`. Do not cite 65.2s vs 221.2s as a statistically significant speedup across all 28 goals.

---

## H. Google XYZ Resume Bullets

### Top 5 Strongest Overall Bullets
1. **[AI/ML & Agentic Systems]** Engineered a 19-node LangGraph Plan-and-Execute agent with bounded adaptive replanning (`MAX_REPLAN=8`) and SQLite checkpointing, validated by 409 automated tests, by implementing custom state reducers, novelty detection (`check_new_info_node`), and risk-based conditional routing (`src/agents/plan_execute/graph.py`). *(VERIFIED — Ready to use)*
2. **[Backend & Security]** Hardened untrusted LLM code execution with timeout, memory, and outbound network controls, verified across 23 sandbox tests (`test_sandbox_runner.py`, `test_sandbox_network_guard.py`), by building a subprocess sandbox with `sitecustomize.py` DNS allowlisting and destructive command filtering (`src/sandbox/`). *(VERIFIED — Ready to use)*
3. **[AI/ML & Tooling]** Built a 2-step dynamic Python tool synthesis pipeline with schema declaration, sandbox validation, and registry caching, eliminating redundant codegen across multi-step workflows (`src/synthesis/`, `nodes/synthesis.py`). *(VERIFIED — Ready to use)*
4. **[Full-Stack / SWE]** Developed a dual-mode React/TypeScript and FastAPI WebSocket interface supporting real-time step streaming, replay scrubbing, and inline Human-in-the-Loop approval interrupts across 7 high-risk tool categories (`src/api/main.py`, `frontend/src/App.tsx`). *(VERIFIED — Ready to use)*
5. **[ML Evaluation]** Designed a 3-arm controlled ablation harness (`ReAct` vs. `Plan-and-Execute` vs. `Plan-and-Execute + Synthesis`) and a 28-goal golden dataset across 5 failure/complexity categories with LLM-as-judge and exact-match cross-checking (`src/eval/`). *(VERIFIED — Ready to use)*
6. **[AI/ML & Systems]** Built a macOS desktop computer-use agent that executes natural-language GUI tasks via planner/decider LLM calls over live AX trees and screenshots, with a fail-closed safety layer (hit-test ownership verification, post-approval refocus, host-terminal exclusion) and a replay-based eval harness — 153 automated tests, 9-case suite with 4/4 adversarial safety cases (`src/desktop/`). *(VERIFIED — Ready to use)*

### Role-Specific Variations
- **LLM/GenAI Engineer:** Implemented multi-provider LLM abstraction (OpenRouter, Groq, Anthropic, Ollama) and vision-enabled browser automation (`browser-use` + Gemma-4-26B) with HITL approval gates for external side effects (`src/agents/plan_execute/llm.py`, `nodes/browser.py`).
- **Software Engineer / Backend:** Built a FastAPI + WebSocket execution server backed by SQLite state checkpointing and a React Debugger UI with live run streaming and arm-comparison views (`src/api/`, `frontend/`).

---

## I. Engineering Differentiators
- Goes far beyond a basic LangChain tutorial: custom state reducers (`state.py:40-125`), `sitecustomize.py` socket interception (`network_guard.py`), 2-step tool synthesis with caching, SQLite interrupt/resume checkpointing, and a 3-arm ablation framework with explicit caveat reporting.
- Documents real production-style regression fixes (`README.md:525-534`): premature-synthesis bug, silent-stub bug, reducer accumulation bug, and skipped-vs-failed terminal state handling.

---

## J. Testing and Validation
- **Test Suite:** 409 pytest tests repo-wide (`pytest -m "not live"`), including `tests/test_desktop.py` (153 tests) covering the desktop agent's safety classifier, element resolution, hit-test ownership, refocus ordering, and all five terminal statuses end-to-end via fakes. *(Verified: 409 passed, 2 skipped, 9 deselected.)*
- **Known Limitation:** `RLIMIT_AS` memory enforcement test is skipped on macOS (`README.md:521-522`).

---

## K. Deployment and Production Readiness
- **Classification:** Functional Application / Research Prototype (local FastAPI + React via `start.sh`, `python -m src.desktop.main` desktop agent, `.env.example`).
- **Constraints:** Uses subprocess sandboxing rather than container/VM isolation; full 28-goal ablation benchmark is incomplete.

---

## L. Security, Scalability and Technical Debt
- **Security Controls:** Subprocess timeout (`15s`), `RLIMIT_AS` (`256MB` on Linux), `rm` blocked in shell runner, `sitecustomize.py` DNS/socket allowlist, HITL approval gate for 7 high-risk tools.
- **Tech Debt / Gaps:** Subprocess sandbox is weaker than container/seccomp isolation; `RLIMIT_AS` unsupported on macOS; `arm_runner.py` uses a runtime monkey-patch for Arm 2; full 28-goal evaluation pending.

---

## M. Technical Interview Preparation
- **Key Questions:**
  1. Why use Plan-and-Execute over ReAct, and when does ReAct still win? *(Context growth O(T²) vs structured plan; small single-step tasks favor ReAct).*
  2. How do you prevent infinite replanning loops? *(`MAX_REPLAN=8`, `replace_consecutive_identical_replans` reducer, `SKIPPED` terminal status).*
  3. How does `sitecustomize.py` enforce network allowlisting in child Python processes? *(Intercepts socket/DNS resolution at interpreter startup).*
  4. How do LangGraph SQLite checkpointers enable HITL approval? *(Graph suspends at `approval_node` interrupt, persists state to SQLite, resumes on WebSocket/API approval).*
- **30s Pitch:** "I built a 19-node LangGraph Plan-and-Execute agent with dynamic Python tool synthesis, a hardened subprocess sandbox, Human-in-the-Loop approval gates, and a React WebSocket debugger—plus a standalone macOS desktop agent that drives the GUI via planner/decider LLM calls with fail-closed safety gates, and a 28-goal, 3-arm ablation harness comparing the architecture against a ReAct baseline."

---

## N. Missing Information Requiring Confirmation
- Complete 28-goal 3-arm ablation metrics (currently only `n=1` partial reports exist in `eval_results/`).
- Whether any external users or coursework/internship evaluations used this system.

---

## O. Role-Specific Relevance
| Role | Score (/10) | Reasoning |
|---|---|---|
| LLM/GenAI Engineer Intern | 9.5/10 | Deep LangGraph, dynamic tool synthesis, multi-provider routing, browser vision agent, eval harness |
| AI/ML Engineer Intern | 9.0/10 | Strong agentic architecture + controlled ablation design |
| Software Engineer Intern | 8.5/10 | Full-stack FastAPI/WebSocket/React + 409 tests + subprocess sandboxing + macOS desktop agent |
| Backend Engineer Intern | 8.0/10 | Stateful async orchestration, SQLite checkpointing, process management |
| Forward Deployed Engineer Intern | 8.5/10 | End-to-end HITL workflows, browser automation, practical safety guardrails |
| ML Engineer Intern | 7.0/10 | Evaluation methodology strong, though no model training/fine-tuning |

---

## P. ATS Keyword Inventory
- **Strong Evidence:** Python, LangGraph, FastAPI, React, TypeScript, WebSockets, SQLite, Pydantic, Pytest, Subprocess Sandboxing, Human-in-the-Loop (HITL), Dynamic Tool Synthesis, Plan-and-Execute, ReAct, LLM-as-a-Judge, Ablation Study, Tavily, Browser Automation.
- **Supporting Evidence:** OpenRouter, Groq, Anthropic, Ollama, macOS Accessibility APIs, CGEvent, pytest.

---

## Q. Final Achievement Inventory
| Achievement | X | Y | Z | Evidence | Resume Ready? |
|---|---|---|---|---|---|
| LangGraph Plan-Execute Engine | Built stateful multi-step agent | 19 nodes, `MAX_REPLAN=8`, 409 repo tests | Custom reducers, novelty check, SQLite checkpointing | `src/agents/plan_execute/graph.py` | Yes |
| Subprocess Sandbox | Isolated untrusted LLM code | 23 sandbox/network tests, 15s timeout | `sitecustomize.py` DNS allowlist, `rm` block | `src/sandbox/runner.py`, `network_guard.py` | Yes |
| Dynamic Tool Synthesis | Enabled runtime tool creation | 2-step synthesis + registry cache | Schema declaration → sandboxed codegen → cache | `src/synthesis/`, `nodes/synthesis.py` | Yes |
| HITL + Dual-Mode Web UI | Added human oversight & replay | 7 high-risk tools gated, live WebSocket UI | `approval_node` interrupts + React Debugger | `nodes/human.py`, `frontend/src/App.tsx` | Yes |
| 3-Arm Ablation Harness | Benchmarked agent architectures | 28-goal dataset, 3 arms (n=1 partial report) | `arm_runner.py`, `judge.py`, `golden_dataset.py` | `src/eval/` | Yes (state n=1 caveat) |
| macOS Desktop Agent | Autonomous GUI control, fail-closed | 153 desktop tests, 9-case suite, 4/4 safety | AX hit-test ownership, refocus, Space settle, replay eval | `src/desktop/` | Yes |
