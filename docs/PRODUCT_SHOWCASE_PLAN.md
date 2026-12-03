# Product Showcase & Web UI Redesign Plan

> **Goal:** Transform the Automated Coding Task Factory from a developer CLI/admin dashboard into a **flagship, product-grade web application** with a memorable brand name, studio-quality UI/UX, interactive visual proofs, and a **publicly hostable Web Showcase** alongside the **live local Docker Studio** (`python -m factory ui`).

---

## 1. Product Identity & Naming Options

| Candidate Name | Positioning & Tagline | Why It Works |
|---|---|---|
| **BenchForge** *(Recommended)* | *"Autonomous Coding Benchmark Factory — From Clean Commit to Container-Verified Tasks."* | Crisp, memorable, SaaS/dev-tool feel (`Bench`marks + `Forge` fabrication & hardening). Sounds like a funded AI infra startup. |
| **HarborSmith** | *"Precision-Forged Harbor 0.25.x Evaluation Tasks for Frontier Coding Agents."* | Ties directly to the Harbor benchmark ecosystem with a craftsmanship brand identity. |
| **SpecFoundry** | *"Zero-Handcraft Coding Benchmarks with Automated Spec Audits & Mutation Proof."* | Highlights specification-first isolation and industrial repeatability. |
| **EvalForge** | *"Self-Healing Evaluation Suites for Autonomous Software Engineering Agents."* | Broadly recognizable to AI labs, recruiters, and hackathon judges. |
| **TaskLoom** | *"Weave Verified, Diverse, Mutation-Hardened Coding Tasks from Any Repository."* | Clean, distinctive, modern developer brand. |

---

## 2. Dual-Mode Web Architecture (Live Studio + Public Showcase)

A major trap with Docker-powered AI apps is hosting: public static/serverless platforms (Cloudflare Pages, Netlify, Vercel, GitHub Pages) cannot run local Docker-in-Docker, and exposing live LLM API keys publicly is unsafe.

We solve this cleanly with **one unified frontend** powering **two seamless modes**:

```mermaid
flowchart LR
    Core["Unified Product UI (HTML/CSS/JS + SVG Visuals)"] --> ModeA
    Core --> ModeB

    subgraph ModeA ["Mode A: Live Local Studio (python -m factory ui)"]
        FA["FastAPI + SSE Server (localhost:8080)"]
        FA --> Docker["Live Docker + Harbor 0.25.0"]
        FA --> Env["Local .env API Keys (Never exposed)"]
    end

    subgraph ModeB ["Mode B: Public Web Showcase ($0 Static Hosting)"]
        Exp["python -m factory export-showcase"]
        Exp --> Bundle["showcase_dist/ (index.html + showcase_data.json)"]
        Bundle --> Host["Cloudflare Pages / Netlify / GitHub Pages / Vercel"]
    end
```

### What Each Mode Supports
| Capability | Live Local Studio (`localhost:8080`) | Public Web Showcase (Live Public URL) |
|---|---|---|
| Full Product Landing & Interactive Architecture Tour | Yes | Yes |
| Explore all 5 Verified Tasks (Rendered Markdown Specs, Split Diffs, Tests) | Yes | Yes |
| Interactive Spec-to-Test Audit & Zero-Overlap Diversity Matrix | Yes | Yes |
| Interactive Mutation Kill Lab (14 Mutants + Side-by-Side Diffs) | Yes | Yes |
| Context Engine Token-Savings Visualizer (100k → 1k tokens) | Live benchmark | Embedded verified benchmark |
| Interactive Replay Mode ("Watch 5-Task Pipeline Run") | Live SSE **+ Replay** | **Authentic Replay Mode** (safe, instant, \$0 API cost) |
| Trigger New Live Docker / Harbor / LLM Runs | Yes | Disabled with clear "Run Locally via CLI" modal |
| API Keys / Secrets Exposed | **Zero** (boolean status only) | **Zero** (not bundled at all) |

---

## 3. Product UI/UX Redesign Blueprint

Upgrade from a basic utility dashboard to a **Linear / Vercel / Stripe-caliber Developer Product**:

### 3.1 Visual Design System
- **Palette & Typography:**
  - Deep obsidian slate (`#070b14`) with subtle indigo/cyan atmospheric glow, layered glass cards (`rgba(17,24,39,0.72)`), razor-sharp `1px` borders, semantic emerald/amber/rose status accents.
  - Optional **Theme Toggle** (Dark Mission Control default + crisp Light Editorial mode for bright projector presentations!).
  - Clean sans-serif UI (`Inter` / system) + crisp monospace (`JetBrains Mono`) for code, diffs, and Harbor commands.
- **Custom Brand Mark:** Minimalist geometric SVG emblem (anvil/hex-container icon) + `BenchForge` wordmark + live `v1.0 · Harbor 0.25.0 Verified` badge.

### 3.2 Five Flagship Views (Clean Left Sidebar or Top Product Nav)

1. **Overview / Product Showcase (Landing View)**
   - **Hero Banner:** Crisp value proposition, 4 headline proof counters (`5/5 Harbor Verified`, `92.9% Mutation Kill Rate`, `2,434 Baseline Regression Tests`, `98.9% Token Reduction`), plus primary CTAs (**Explore 5 Verified Tasks**, **Replay Pipeline Run**, **Launch Live Run**).
   - **Interactive 6-Stage Pipeline Diagram:** Horizontal animated pipeline (`Analyze → Harvest p2p → Disjoint Ideate → Spec/Test/Audit → Harbor Proof → AST Mutate`). Clicking any stage expands an inline technical drawer explaining the exact algorithm (Merkle cache, Personalized PageRank, AST Zoom, Subprocess-isolated `grade.py`, Mutation-Guided Hardening).
   - **Definition-of-Done Verification Checklist:** Visual pass/fail checklist mapped 1-to-1 against `plan.md` Section 5 (all 6 green checkmarks!).

2. **Task Showcase & Deep Inspector (`task_01` – `task_05`)**
   - **Visual Task Cards Grid:** Subsystem color badge, feature title, modified file pill (`src/click/types.py`), `nop=0.0` / `oracle=1.0` badges, `f2p` count, and mini mutation kill dots (`● ● ●`).
   - **Rich Task Drawer / Split View:**
     - **Rendered `instruction.md`:** Real client-side Markdown rendering (formatted headings, tables, syntax-tinted Python blocks, callouts — no raw `<pre>` walls of text!).
     - **Side-by-Side / Unified Color Diff Viewer:** Line numbers, green/red highlights, copy button for `solution/patch.diff`.
     - **Spec-to-Test Traceability View:** Interactive list where clicking any `test_*` function highlights its verified verbatim quote from `instruction.md`!
     - **Harbor Execution Proof:** Exact `harbor run` CLI commands with one-click copy, reward breakdown (`0.0` vs `1.0`), and `2,434` baseline regression proof.

3. **Mutation Kill Lab (Killer Differentiator for Judges!)**
   - **SVG Radial Donut Chart:** `13 / 14` (**92.9%**) vs. `90%` threshold marker.
   - **Before/After Hardening Spotlight:** Highlights how `task_05_m2` (`case_sensitive: True → False`) originally survived (`1.0`), triggered automated Mutation-Guided Test Hardening, added spec-justified tests, passed Spec-to-Test Audit, and flipped to **KILLED (`0.9091`)**.
   - **Filterable Mutant Matrix:** Filter by task, AST operator (`invert_conditional`, `remove_validation_guard`, `corrupt_return`, `flip_comparison`, `flip_bool_literal`), or status (`KILLED`/`SURVIVED`), with expandable color-coded `mutant.diff` side-by-side against `patch.diff`.

4. **Diversity & Context Engine Lab**
   - **5×5 Subsystem Isolation Heatmap:** Visual grid showing 5 disjoint Click modules (`types.py`, `formatting.py`, `termui.py`, `decorators.py`, `testing.py`) along the diagonal with `0` off-diagonal file or AST-symbol collisions.
   - **VS Code / Aider / Cursor Token Optimization Charts:**
     - Animated comparison bars: Raw `src/click/` (**100,342 tokens**) vs. Aider PageRank RepoMap (**~1,000 tokens · -99.0%**) and `src/click/core.py` (**31,779 tokens**) vs. Claude AST Symbol Zoom (**2,359 tokens · -92.6%**).
     - Merkle SQLite index speedup card (`374 ms` cold → `60 ms` cached).

5. **Studio Runner & Audit Report**
   - **In Live Studio Mode:** Full pipeline launcher, live SSE terminal stream, Re-Verify / Re-Mutate per task, Stop Job.
   - **In Public Showcase Mode:** **Interactive Pipeline Replay** (plays back the real 5-task run step-by-step in ~15 seconds so web visitors feel the factory running live!) + copyable CLI Quickstart commands + full rendered `VALIDATION_REPORT.md` with `.md` / `.json` export buttons.

---

## 4. Public Web Hosting Strategy

| Platform | Cost | Setup Time | Custom Domain + HTTPS | Best For |
|---|---|---|---|---|
| **Cloudflare Pages** *(Recommended)* | Free | ~2 min | Free (`*.pages.dev` or custom) | Global edge speed, instant folder/Git deploy. |
| **Netlify** | Free | ~2 min | Free (`*.netlify.app` or custom) | Drag-and-drop or CLI instant deploy. |
| **GitHub Pages** | Free | ~2 min | Free (`<user>.github.io/<repo>`) | Lives directly inside your submission GitHub repo! |
| **Vercel** | Free | ~2 min | Free (`*.vercel.app` or custom) | Instant static deploy from GitHub or CLI. |

---

## 5. Implementation Roadmap (Single Clean Session)

1. **Step 1 — Static Showcase Exporter (`factory/exporter.py` + `python -m factory export-showcase`):**
   - Bundles verified `factory_summary.json`, all 5 tasks (`instruction.md`, `patch.diff`, `test_feature.py`, `task.toml`, `Dockerfile`, `solve.sh`, `fail_to_pass.json`), all 14 `mutant.diff` files, `VALIDATION_REPORT.md`, and live `context_benchmark` JSON into `showcase_dist/showcase_data.json` (with strict zero-secret guarantee!).
2. **Step 2 — Branded Product UI (`factory/static/index.html` + modular CSS/JS assets):**
   - Build the full 5-view branded product web app with client-side Markdown rendering, SVG charts (Mutation Donut, Token Savings Bars, 5×5 Diversity Grid), Diff Viewer, Interactive Pipeline Replay, Dark/Light theme toggle, and automatic detection of **Live Studio API** vs. **Static Showcase Bundle**.
3. **Step 3 — Verify Both Modes:**
   - Test **Live Studio Mode** via `python -m factory ui` (`http://127.0.0.1:8080`) + automated `pytest` tests in `tests/test_web_ui.py`.
   - Test **Static Showcase Mode** by serving `showcase_dist/` locally (`python -m http.server`) and confirming zero console errors and zero broken fetches.
4. **Step 4 — Deploy Live Web URL & Demo Prep:**
   - Push `showcase_dist/` to Cloudflare Pages / Netlify / GitHub Pages for a live shareable link you can put right on Slide 1 of your December 20 presentation and in `README.md`!

---

## 6. 3-Minute Presentation Demo Flow (December 20)
1. **0:00 – 0:30 (Overview Hero):** Open live branded URL → show the 6 green Acceptance Criteria (`5/5 Accepted`, `92.9% Mutation Kill Rate`, `0 Overlaps`, `2,434 Baseline Tests`).
2. **0:30 – 1:15 (Context Engine Lab):** Show how our VS Code / Aider / Cursor-inspired Context Engine cuts `pallets/click` from `100,342` → `~1,000` tokens (`99%` saved) with zero GPU/vector DB.
3. **1:15 – 2:00 (Task Inspector & Mutation Kill Lab):** Open `task_01` (`RegexMatch`) and `task_05` (`assert_output_contains`), show rendered spec → split `patch.diff` → Spec-to-Test verbatim quotes → show how automated test hardening killed `task_05_m2` (`1.0` → `0.9091`).
4. **2:00 – 3:00 (Live Studio / CLI Proof):** Switch to Live Studio (`localhost:8080`) or terminal and show `python -m factory run ...` executing cleanly inside Docker + Harbor `0.25.0`.
