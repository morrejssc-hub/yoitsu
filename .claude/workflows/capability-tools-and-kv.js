export const meta = {
  name: 'capability-tools-and-kv',
  description: 'Extend Capability with an in-loop tools() hook, add a key-addressed KV backend + KvCapability + kv_get/kv_put tools, fully tested',
  phases: [
    { title: 'Implement', detail: 'opus: capability tools() hook + wiring + KV backend + KvCapability + kv_get/kv_put + tests', model: 'opus' },
    { title: 'Review', detail: 'sonnet x3 lenses: correctness(re-run tests) / design-fidelity / test-quality' },
    { title: 'Fix', detail: 'opus: apply confirmed findings, re-verify full suite' },
  ],
}

const REPO = '/root/yoitsu'

const IMPLEMENT_PROMPT = `You are implementing a focused, interdependent change in the uv-workspace monorepo at ${REPO}.
Packages: packages/yoitsu-contracts (shared contracts) and packages/palimpsest (the agent unit).
Run tests with: cd ${REPO} && uv run pytest packages/<pkg>/tests -q   (both packages must stay green; baseline is ~180 palimpsest passing, 0 fail).

## Background (the design, already decided — implement it faithfully)

The agent unit runs a four-stage-ish pipeline (runner.py): capability.setup* -> context -> interaction(LLM loop) -> capability.finalize*. Per ADR-0016 the capability model (setup/finalize) REPLACES the legacy preparation_fn/publication_fn path. The 'Capability' Protocol today (packages/palimpsest/palimpsest/runtime/capability.py) only has setup(ctx)->list[EventData] and finalize(ctx)->FinalizeResult — lifecycle BOOKENDS (before/after the loop).

The gap we are closing: a capability cannot contribute a tool callable DURING the interaction loop. We need a key-value store (KV) whose kv_get/kv_put are called by the agent mid-loop (it is the substrate for emergent memoization in the v1 experiment). That is neither setup nor finalize. So:

GOAL A — Extend Capability into a three-phase feature module:
  - setup(ctx) -> list[EventData]            (before loop; acquire/provision)  [exists]
  - tools(ctx) -> list[...]                  (NEW: in-loop tools this capability contributes)
  - finalize(ctx) -> FinalizeResult          (after loop; release/commit)      [exists]
  Any subset may be used. GitWorkspaceCapability uses only setup+finalize (no in-loop tool). Make tools() OPTIONAL with a safe default (a capability without tools() contributes none) so existing capabilities (GitWorkspaceCapability, CleanupCapability) keep working unchanged.

GOAL A-wiring — In runner.py, AFTER capability setup runs (it already does setup at the top of the try block) and where tools are assembled (_setup_tools / UnifiedToolGateway, ~line 294), collect the tools contributed by each needed capability and merge them as a THIRD tool source alongside builtin (bash/spawn) and bundle (spec.tools). The ordering is already correct: capability setup happens before _setup_tools, so a capability's tools() can close over a handle that its setup() placed in ctx.resources. Read packages/palimpsest/palimpsest/runtime/tools.py to see how UnifiedToolGateway merges builtin + bundle tools and add the capability source in the same idiom (ToolSpec shape, schema(), execute()).

GOAL B — Key-addressed KV backend (the v1 memo substrate):
  The existing artifact backend (packages/yoitsu-contracts/src/yoitsu_contracts/artifact_backend.py + local_fs_backend.py) is HASH-addressed: store_blob(data)->ArtifactRef. Memoization needs to look up by a SEMANTIC key the agent chooses BEFORE it has the value ("has anyone computed f(3,7)?"). Add a SMALL key-addressed interface — prefer a NEW focused abstraction (e.g. KvBackend Protocol) + a local-fs implementation, do NOT muddy the hash-addressed ArtifactBackend:
    put(key: str, value: bytes) -> None
    get(key: str) -> bytes | None        (None on miss)
    exists(key: str) -> bool
    list_keys(prefix: str = "") -> list[str]
  Local-fs impl: store each entry under a kv root; key may be any string, so map key->safe filename (e.g. sha256(key) hex) and persist the original key with the value (so list_keys can return real keys). Keep it simple; v1 scale is small. Overwrite semantics: put replaces.

GOAL C — KvCapability + kv_get/kv_put tools (ties A+B together):
  - KvCapability (in capability.py, registered in BUILTIN_CAPABILITIES under name "kv"):
      setup: open/bind a KV namespace handle (local-fs KvBackend rooted somewhere sensible, e.g. under the job's resources/scratch or a configured kv root) and put it into ctx.resources.
      tools: return [kv_get, kv_put] bound to that handle.
      finalize: trivial (flush/no-op) returning success=True.
  - kv_get(key)->value/"" and kv_put(key, value)->ok as builtin-style ToolSpecs in tools.py, executed against the handle from ctx.resources / runtime_context. They are GENERIC (mechanism-not-policy): kv_get/kv_put, NOT a "memo" tool. The agent constructs memoization itself.

## Constraints
- Do NOT break the existing test suites. Run BOTH packages' tests before and after.
- Follow existing patterns (dataclasses, Protocol, loguru, the ToolSpec/execute idiom already in tools.py, the FinalizeResult/EventData contracts in yoitsu_contracts). Read the files first.
- mechanism-not-policy: generic kv_get/kv_put only.
- Keep the change minimal and cohesive. Do NOT delete the legacy preparation/publication path in this task (that is a separate cleanup) — only ADD the tools() hook and KV.
- Do NOT commit. Leave changes uncommitted in the working tree.

## Tests to ADD (must actually exercise the new paths, not trivial)
1. Capability tools() wiring: a fake/stub capability whose tools() returns one tool; assert that tool is present in the UnifiedToolGateway schema AND is executable through the same path the interaction loop uses. (If wiring through the full runner is heavy, test UnifiedToolGateway's merge of a capability tool source directly — but prove the third source reaches tool execution.)
2. KvBackend roundtrip: put/get, get-miss returns None, exists true/false, overwrite replaces, list_keys with and without prefix returns real keys.
3. KvCapability: setup places a usable handle in ctx.resources; tools() returns kv_get+kv_put; a put via kv_put then kv_get returns the value; finalize success=True.
4. Backward-compat: a capability WITHOUT tools() (e.g. CleanupCapability) still works and contributes no tools.

## Deliverable
Implement everything, run both test suites to green, and return a structured summary. Be precise about every file you touched and any design decision you had to make (e.g. KvBackend location, where the kv root lives, how kv_get/kv_put reach the handle).`

const IMPL_SCHEMA = {
  type: 'object',
  additionalProperties: false,
  required: ['filesChanged', 'designDecisions', 'testCommand', 'testOutputTail', 'allTestsPass', 'newTests', 'deviations', 'risks'],
  properties: {
    filesChanged: { type: 'array', items: { type: 'string' }, description: 'repo-relative paths created or edited' },
    designDecisions: { type: 'string', description: 'key choices: KvBackend shape/location, kv root, how kv_get/kv_put reach the handle, how cap tools merge into the gateway' },
    testCommand: { type: 'string' },
    testOutputTail: { type: 'string', description: 'last ~25 lines of the pytest run for BOTH packages' },
    allTestsPass: { type: 'boolean' },
    newTests: { type: 'array', items: { type: 'string' }, description: 'names/paths of tests added' },
    deviations: { type: 'string', description: 'anything done differently from the brief, and why' },
    risks: { type: 'string', description: 'remaining risks / things a reviewer should scrutinize' },
  },
}

const FINDINGS_SCHEMA = {
  type: 'object',
  additionalProperties: false,
  required: ['lens', 'summary', 'findings'],
  properties: {
    lens: { type: 'string' },
    summary: { type: 'string' },
    findings: {
      type: 'array',
      items: {
        type: 'object',
        additionalProperties: false,
        required: ['title', 'severity', 'file', 'detail', 'isReal', 'suggestedFix'],
        properties: {
          title: { type: 'string' },
          severity: { type: 'string', enum: ['high', 'medium', 'low'] },
          file: { type: 'string' },
          detail: { type: 'string' },
          isReal: { type: 'boolean', description: 'true only if you verified it is a genuine defect, not a style nit or speculation' },
          suggestedFix: { type: 'string' },
        },
      },
    },
  },
}

const FIX_SCHEMA = {
  type: 'object',
  additionalProperties: false,
  required: ['applied', 'dismissed', 'testCommand', 'testOutputTail', 'allTestsPass', 'notes'],
  properties: {
    applied: { type: 'array', items: { type: 'string' } },
    dismissed: { type: 'array', items: { type: 'string' }, description: 'findings intentionally not applied, with reason' },
    testCommand: { type: 'string' },
    testOutputTail: { type: 'string' },
    allTestsPass: { type: 'boolean' },
    notes: { type: 'string' },
  },
}

// ---- Phase 1: implement (single opus, main tree, coherent) ----
phase('Implement')
const impl = await agent(IMPLEMENT_PROMPT, {
  label: 'implement:capability-tools+kv',
  phase: 'Implement',
  model: 'opus',
  effort: 'high',
  schema: IMPL_SCHEMA,
})

if (!impl) {
  return { ok: false, stage: 'implement', error: 'implementation agent returned null (died or skipped)' }
}

log(`Implement done. allTestsPass=${impl.allTestsPass}. files=${(impl.filesChanged || []).length}`)

// ---- Phase 2: adversarial review panel (sonnet x3 lenses, parallel) ----
const LENSES = [
  {
    key: 'correctness',
    prompt: `Adversarially review the UNCOMMITTED change in ${REPO} for CORRECTNESS and REGRESSIONS. This change adds a Capability.tools() in-loop hook + a key-addressed KV backend + KvCapability + kv_get/kv_put tools.
Do NOT trust the implementer's claims — RE-RUN the tests yourself:
  cd ${REPO} && uv run pytest packages/palimpsest/tests -q ; uv run pytest packages/yoitsu-contracts/tests -q
Inspect the diff: cd ${REPO} && git --no-pager diff --stat && git --no-pager diff
Look hard for: broken existing tests, a capability tool that never actually reaches tool execution, kv_get/kv_put not wired to the handle setup() created, get-miss not returning None, list_keys/prefix bugs, key->filename collisions, ordering bugs (tools assembled before setup), backward-compat breakage for capabilities without tools(). Report only verified defects (isReal=true) with the exact file/line and a concrete fix. Implementer's own summary for reference:\n${JSON.stringify(impl).slice(0, 4000)}`,
  },
  {
    key: 'design-fidelity',
    prompt: `Adversarially review the UNCOMMITTED change in ${REPO} for DESIGN FIDELITY to the agreed architecture. Read the diff (git --no-pager diff) and the changed files.
The contract being implemented:
  1. Capability becomes a three-phase module: setup(pre) / tools(in-loop, NEW) / finalize(post); tools() OPTIONAL with safe default so existing caps are unchanged.
  2. KV is KEY-addressed (semantic key chosen before the value exists), a NEW focused abstraction, NOT bolted onto the hash-addressed ArtifactBackend.
  3. KV tools are SYSTEM-OWNED and OPT-IN via needs (capability-provided) — they must NOT be evo-mutable bundle tools, and the kv_get/kv_put must be GENERIC (mechanism-not-policy), not a "memo" tool.
Flag violations: KV methods muddying ArtifactBackend; kv tools registered as bundle/evo tools instead of capability-provided; a memo-flavored tool instead of generic put/get; tools() made mandatory (breaks existing caps); the handle leaking outside the capability. Report only real design violations (isReal=true) with file + concrete fix.`,
  },
  {
    key: 'test-quality',
    prompt: `Adversarially review the TESTS added by the UNCOMMITTED change in ${REPO}. Read the new tests (git --no-pager diff) and run them.
Judge whether the tests actually EXERCISE the new behavior or are hollow:
  - Does a test prove a capability-contributed tool reaches actual tool EXECUTION (the path the interaction loop uses), not just that it appears in a list?
  - KV: are miss(None), overwrite, exists true/false, and list_keys(prefix) all covered with real assertions? Is a key with filesystem-unsafe characters tested (key->safe-filename mapping)?
  - KvCapability: is the setup->handle->kv_put->kv_get round-trip tested end to end?
  - Backward-compat: is a capability WITHOUT tools() proven to still contribute zero tools?
Identify MISSING coverage and any test that would pass even if the feature were broken. Report as findings (isReal=true for genuine gaps) with a concrete test to add.`,
  },
]

phase('Review')
const reviews = await parallel(LENSES.map(l => () =>
  agent(l.prompt, { label: `review:${l.key}`, phase: 'Review', model: 'sonnet', effort: 'high', schema: FINDINGS_SCHEMA })
))

const realFindings = reviews
  .filter(Boolean)
  .flatMap(r => (r.findings || []).map(f => ({ ...f, lens: r.lens })))
  .filter(f => f.isReal && (f.severity === 'high' || f.severity === 'medium'))

log(`Review done. real high/medium findings = ${realFindings.length}`)

// ---- Phase 3: fix (opus) only if there are real findings ----
let fix = null
if (realFindings.length > 0) {
  phase('Fix')
  const FIX_PROMPT = `You are fixing confirmed review findings on the UNCOMMITTED change in ${REPO} (Capability.tools() hook + key-addressed KV + KvCapability + kv_get/kv_put).
Apply the fixes for each REAL finding below, or dismiss with a clear reason if a finding is wrong. Then re-run BOTH suites to green:
  cd ${REPO} && uv run pytest packages/palimpsest/tests -q ; uv run pytest packages/yoitsu-contracts/tests -q
Keep changes minimal and cohesive; do not commit. Confirmed findings:\n${JSON.stringify(realFindings, null, 2)}\n\nImplementer summary for context:\n${JSON.stringify(impl).slice(0, 3000)}`
  fix = await agent(FIX_PROMPT, { label: 'fix:review-findings', phase: 'Fix', model: 'opus', effort: 'high', schema: FIX_SCHEMA })
}

return {
  ok: true,
  implement: impl,
  reviewFindings: realFindings,
  reviewSummaries: reviews.filter(Boolean).map(r => ({ lens: r.lens, summary: r.summary })),
  fix,
  finalTestsPass: fix ? fix.allTestsPass : impl.allTestsPass,
}
