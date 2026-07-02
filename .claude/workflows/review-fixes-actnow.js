export const meta = {
  name: 'review-fixes-actnow',
  description: 'Apply the act-now fixes from the external review: strip rejected spawn join/cancel policy, fix bash config schema leak, pytest root collection, stale integration conftest, mutable default/tarfile nits, mark design docs as TARGET',
  phases: [
    { title: 'Implement', detail: 'opus: spawn policy strip + bash leak + pytest root + conftest + nits + docs target', model: 'opus' },
    { title: 'Review', detail: 'sonnet x2: contract-correctness(+rerun all) / docs-and-infra fidelity' },
    { title: 'Fix', detail: 'opus: apply confirmed findings, re-verify' },
  ],
}

const REPO = '/root/yoitsu'

const IMPLEMENT_PROMPT = `Apply a set of small, precise, ALREADY-DECIDED fixes to the uv-workspace monorepo at ${REPO} (packages/yoitsu-contracts, packages/palimpsest). These come from an external code review; each fix below is exact — implement faithfully, do NOT redesign. Read each target region first.
Run tests: per-package  cd ${REPO} && uv run pytest packages/yoitsu-contracts/tests -q ; uv run pytest packages/palimpsest/tests -q   (baseline 135 + 209). After Fix 3 you must ALSO make the ROOT run work: cd ${REPO} && uv run pytest -q  (currently fails at collection with ~11 ModuleNotFoundError).
Do NOT commit. Do NOT touch /root/yoitsu-lab.

== FIX 1 (the important one — keep it surgical): strip the REJECTED spawn join/cancel POLICY from the primitive, keep ONLY the minimal all-complete barrier MECHANISM ==
Rationale: experiment-v1 §2.1 mechanism-not-policy. wait_for=any_success ≈ quorum(1) and on_fail=cancel_siblings are exactly the rejected policy; they are even exposed to the LLM in the spawn tool schema. all_complete is the minimal fork-join barrier the architecture (§2.3) explicitly KEEPS. So: remove any_success + on_fail entirely; keep wait_for defaulting to "all_complete" as the sole barrier; stop exposing join policy to the agent.
Exact edits:
  - packages/yoitsu-contracts/src/yoitsu_contracts/events.py:296-297 (SpawnRequestData): REMOVE the 'on_fail' field. KEEP 'wait_for: str = "all_complete"' but add a short comment that all_complete is the sole join barrier (mechanism-not-policy; any_success/quorum removed).
  - packages/palimpsest/palimpsest/runtime/tools.py:
      * _SPAWN_SCHEMA (~317-323): REMOVE the 'wait_for' and 'on_fail' properties entirely (the agent does not choose join policy).
      * spawn() signature (~339-340): REMOVE the wait_for and on_fail parameters.
      * SpawnRequestData construction (~364-365): drop on_fail; set wait_for="all_complete" (the default).
      * description f-string (~373): remove the "(wait_for=..., on_fail=...)" wording.
  - packages/palimpsest/palimpsest/runtime/mock_llm.py:136: the mock emits spawn arguments {"tasks": ..., "wait_for": "all_complete", "on_fail": "continue"} — REMOVE wait_for and on_fail so the mock calls spawn the way a real LLM now would (just {"tasks": ...}).
  - packages/palimpsest/tests/test_evo_tools.py:76: REMOVE the wait_for="all_complete" kwarg from the spawn call.
  - Grep the whole tree again for wait_for / on_fail / any_success / cancel_siblings and make sure no remaining reference to the REMOVED spawn fields exists (ignore unrelated hits: asyncio.wait_for, retain_on_failure, preparation_failure, budget_variance). Update/remove any test that asserted any_success or cancel_siblings behavior; keep tests asserting the all-complete barrier.

== FIX 2: bash tool exposes 'config' to the LLM (real leak) ==
packages/palimpsest/palimpsest/runtime/tools.py: _function_to_schema's injected_args set (~line 67) is {"workspace","gateway","evo_root","evo_sha","bundle_workspace","bundle_sha","runtime_context"} — it is MISSING "config". bash(command, workspace, config: ToolsConfig|None=None) therefore gets 'config' in bash.__tool_schema__, and the registered wrapper bash_with_config(command, workspace) does NOT accept config, so if the LLM passes config it TypeErrors. FIX: add "config" to the injected_args set. Confirm bash's schema then exposes only command (workspace is already injected).

== FIX 3: pytest root collection collision ==
cd ${REPO} && uv run pytest -q fails at collection because both packages/palimpsest/tests/ and packages/yoitsu-contracts/tests/ are import-name 'tests' packages (each has an empty tests/__init__.py). FIX: (a) add  addopts = "--import-mode=importlib"  to the existing [tool.pytest.ini_options] in ${REPO}/pyproject.toml; (b) DELETE both empty packages/palimpsest/tests/__init__.py and packages/yoitsu-contracts/tests/__init__.py. FIRST grep for any 'from tests' / 'import tests' usages that rely on tests being a package (there appear to be none) — if any exist, adapt them. Goal: BOTH  cd ${REPO} && uv run pytest -q  (collects + passes all 344) AND the per-package invocations stay green.

== FIX 4: stale integration conftest (multi-repo leftover) ==
packages/palimpsest/tests/integration/conftest.py (~lines 7-22) computes PROJECT_ROOT and inserts PROJECT_ROOT/"trenni" and a yoitsu-contracts path from the OLD multi-repo layout; under the monorepo PROJECT_ROOT=packages/palimpsest so those paths don't exist (trenni is not migrated). FIX: point the contracts path at the real monorepo location (mirror the UNIT conftest's CONTRACTS_SRC = PROJECT_ROOT.parent/"yoitsu-contracts"/"src"), and make the trenni path NON-FATAL — if trenni is absent, integration tests that need it should be skipped (e.g. pytest.skip / importorskip), NOT error at collection. Ensure neither root nor per-package collection errors because of this file.

== FIX 5: small nits ==
  - packages/palimpsest/palimpsest/runner.py:141  needs: list[str] = []  is a mutable default. Change to  needs: list[str] | None = None  and normalize inside (needs = needs or []). Check run_job's call site passes through correctly.
  - packages/palimpsest/palimpsest/runner.py:594  tar.extractall(materialized)  has no filter. Add filter="data" with a try/except TypeError fallback to plain extractall (env is Python 3.11.2 where extractall has no filter kwarg — mirror the existing guarded pattern used for artifact extraction in local_fs_backend.py).

== FIX 6: mark design docs as TARGET (not as-built) ==
Add a short, prominent banner near the top of BOTH ${REPO}/docs/palimpsest-architecture.md and ${REPO}/docs/experiment-v1-emergent-memoization.md, and update ${REPO}/docs/README.md's status line. The banner must say (in Chinese, matching the docs' tone): these documents are the **Gen-2 TARGET design**, not a description of current code. Current implementation is mid-migration: the palimpsest unit (scriptio + job-control I/O) is migrated and runs, but trenni (orchestrator) is NOT migrated, and credit conservation / weighted-reference-count termination / the re-entrant parent / a shared spawn-tree KV root / the v1 task harness are NOT yet built. Do not read commit messages like "符合新 palimpsest 定义" or "全绿(分包)" as "已实现/已对齐". Keep all other doc content intact.

== Deliverable ==
Implement all six, run per-package AND root test suites to green, return a structured summary: every file touched, the exact spawn fields removed, confirmation the root pytest run now collects + passes (give the tail), and any deviation/risk.`

const IMPL_SCHEMA = {
  type: 'object', additionalProperties: false,
  required: ['filesChanged', 'spawnFieldsRemoved', 'rootPytestWorks', 'perPackagePass', 'rootTestTail', 'deviations', 'risks'],
  properties: {
    filesChanged: { type: 'array', items: { type: 'string' } },
    spawnFieldsRemoved: { type: 'string', description: 'exactly which fields/params/schema-props were removed and from where' },
    rootPytestWorks: { type: 'boolean', description: 'cd /root/yoitsu && uv run pytest -q now collects and passes' },
    perPackagePass: { type: 'boolean' },
    rootTestTail: { type: 'string', description: 'last ~15 lines of the ROOT pytest run' },
    deviations: { type: 'string' },
    risks: { type: 'string' },
  },
}

const FINDINGS_SCHEMA = {
  type: 'object', additionalProperties: false,
  required: ['lens', 'summary', 'findings'],
  properties: {
    lens: { type: 'string' }, summary: { type: 'string' },
    findings: { type: 'array', items: {
      type: 'object', additionalProperties: false,
      required: ['title', 'severity', 'file', 'detail', 'isReal', 'suggestedFix'],
      properties: {
        title: { type: 'string' }, severity: { type: 'string', enum: ['high','medium','low'] },
        file: { type: 'string' }, detail: { type: 'string' },
        isReal: { type: 'boolean' }, suggestedFix: { type: 'string' },
      },
    } },
  },
}

const FIX_SCHEMA = {
  type: 'object', additionalProperties: false,
  required: ['applied', 'dismissed', 'rootPytestWorks', 'perPackagePass', 'testTail', 'notes'],
  properties: {
    applied: { type: 'array', items: { type: 'string' } },
    dismissed: { type: 'array', items: { type: 'string' } },
    rootPytestWorks: { type: 'boolean' }, perPackagePass: { type: 'boolean' },
    testTail: { type: 'string' }, notes: { type: 'string' },
  },
}

phase('Implement')
const impl = await agent(IMPLEMENT_PROMPT, { label: 'implement:actnow-fixes', phase: 'Implement', model: 'opus', effort: 'high', schema: IMPL_SCHEMA })
if (!impl) return { ok: false, stage: 'implement', error: 'implement agent returned null' }
log(`Implement done. rootPytestWorks=${impl.rootPytestWorks} perPackagePass=${impl.perPackagePass} files=${(impl.filesChanged||[]).length}`)

phase('Review')
const LENSES = [
  { key: 'contract-correctness', prompt: `Adversarially review the UNCOMMITTED change in ${REPO}. Focus: FIX 1 (spawn policy strip) and FIX 2 (bash leak). RE-RUN tests yourself, do not trust claims:
  cd ${REPO} && uv run pytest -q ; uv run pytest packages/palimpsest/tests -q ; uv run pytest packages/yoitsu-contracts/tests -q
Inspect: cd ${REPO} && git --no-pager diff
Verify: (a) on_fail is GONE everywhere (contract, tool schema, spawn signature, construction, mock, tests); any_success and cancel_siblings are GONE; wait_for still defaults to "all_complete" and the fork-join barrier still works. (b) NO dangling reference to a removed field (grep wait_for/on_fail/any_success/cancel_siblings, ignore asyncio.wait_for/retain_on_failure/preparation_failure/budget_variance). (c) bash schema no longer exposes 'config' (config added to injected_args) and bash still executes. Report only verified defects (isReal=true) with exact file + fix.` },
  { key: 'infra-docs-fidelity', prompt: `Adversarially review the UNCOMMITTED change in ${REPO}. Focus: FIX 3 (pytest root collection), FIX 4 (integration conftest), FIX 5 (mutable default + tarfile filter), FIX 6 (docs TARGET banners). Read the diff and run: cd ${REPO} && uv run pytest -q (must collect + pass all 344) and confirm per-package still green.
Verify: (a) both tests/__init__.py deleted AND import-mode=importlib added; root run truly collects with no ModuleNotFoundError; no 'from tests' import was broken. (b) integration conftest no longer errors at collection and trenni-absence is skip-not-error. (c) runner needs default is None-normalized; tarfile filter has a 3.11 TypeError fallback. (d) the docs banners were ADDED to architecture + experiment-v1 + README without deleting or mangling existing content, and clearly say TARGET/not-as-built. Report only verified defects (isReal=true).` },
]
const reviews = await parallel(LENSES.map(l => () => agent(l.prompt, { label: `review:${l.key}`, phase: 'Review', model: 'sonnet', effort: 'high', schema: FINDINGS_SCHEMA })))
const realFindings = reviews.filter(Boolean).flatMap(r => (r.findings||[]).map(f => ({ ...f, lens: r.lens }))).filter(f => f.isReal && f.severity !== 'low')
log(`Review done. real high/medium findings = ${realFindings.length}`)

let fix = null
if (realFindings.length > 0) {
  phase('Fix')
  const FIX_PROMPT = `Fix the confirmed review findings on the UNCOMMITTED change in ${REPO}, or dismiss with reason if wrong. Then re-verify: cd ${REPO} && uv run pytest -q (all 344) and per-package green. Do not commit. Findings:\n${JSON.stringify(realFindings, null, 2)}`
  fix = await agent(FIX_PROMPT, { label: 'fix:actnow', phase: 'Fix', model: 'opus', effort: 'high', schema: FIX_SCHEMA })
}

return {
  ok: true,
  implement: impl,
  reviewFindings: realFindings,
  reviewSummaries: reviews.filter(Boolean).map(r => ({ lens: r.lens, summary: r.summary })),
  fix,
  finalRootPytestWorks: fix ? fix.rootPytestWorks : impl.rootPytestWorks,
}
