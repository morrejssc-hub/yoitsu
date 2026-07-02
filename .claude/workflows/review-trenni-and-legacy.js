export const meta = {
  name: 'review-trenni-and-legacy',
  description: 'Adversarially review the integrated, uncommitted result of (A1) thin-trenni migration + (B) palimpsest legacy preparation/publication removal, before commit',
  phases: [
    { title: 'Review', detail: 'sonnet x2: integration-correctness(rerun all) / migration+legacy hygiene & design fidelity' },
    { title: 'Fix', detail: 'opus: apply confirmed findings, re-verify' },
  ],
}

const REPO = '/root/yoitsu'

const FINDINGS_SCHEMA = {
  type: 'object', additionalProperties: false,
  required: ['lens', 'summary', 'findings'],
  properties: {
    lens: { type: 'string' }, summary: { type: 'string' },
    findings: { type: 'array', items: {
      type: 'object', additionalProperties: false,
      required: ['title','severity','file','detail','isReal','suggestedFix'],
      properties: {
        title:{type:'string'}, severity:{type:'string',enum:['high','medium','low']},
        file:{type:'string'}, detail:{type:'string'}, isReal:{type:'boolean'}, suggestedFix:{type:'string'},
      },
    } },
  },
}
const FIX_SCHEMA = {
  type:'object', additionalProperties:false,
  required:['applied','dismissed','allGreen','testTail','notes'],
  properties:{ applied:{type:'array',items:{type:'string'}}, dismissed:{type:'array',items:{type:'string'}},
    allGreen:{type:'boolean'}, testTail:{type:'string'}, notes:{type:'string'} },
}

const COMMON = `The monorepo at ${REPO} has UNCOMMITTED, already-integrated changes from two parallel migrations:
(A1) a thin 'trenni' orchestrator migrated from /root/yoitsu-lab/_external/trenni into packages/trenni (KEEP: config, runtime_types, state, scheduler, spawn_handler, runtime_builder, local_orchestrator + event_bus/event_log re-export shims; PRUNED: podman/pasloe/supervisor/isolation/control_*/workspace_manager/observation_*/replay/checkpoint/cli/bundle_repository/capability_subprocess). trenni imports the job-layer primitives from palimpsest.job.*.
(B) palimpsest legacy preparation_fn/publication_fn path REMOVED; now a single capability pipeline; a role with needs==[] runs on a scratch tempdir with ZERO capabilities (no git, no publication); stages/workspace.py deleted; JobSpec lost preparation_fn/publication_fn/workspace_fn fields.
Current integrated state: root 'uv run pytest -q' = 419 passed, 1 skipped (contracts 135 / palimpsest 199 / trenni 85+1skip). packages/trenni/ is UNTRACKED so it is NOT in 'git diff' — inspect it directly.
To see everything: cd ${REPO} && git --no-pager diff   (tracked: palimpsest legacy removal + pyproject) AND read packages/trenni/**  AND compare against /root/yoitsu-lab/_external/trenni for migration fidelity.
RE-RUN tests yourself, do not trust the green claim:  cd ${REPO} && uv run pytest -q ; uv run pytest packages/trenni/tests -q ; uv run pytest packages/palimpsest/tests -q`

const LENSES = [
  { key: 'integration-correctness', prompt: `${COMMON}

FOCUS: integration + correctness across the A1↔B seam (neither agent tested with BOTH changes present).
Verify hard:
- trenni imports palimpsest.job.* correctly; the trenni.event_bus / trenni.event_log SHIMS re-export correctly; nothing in trenni still imports a PRUNED module or a now-moved primitive from the wrong place.
- spawn_handler's on_fail handling: SpawnRequestData no longer has on_fail (removed as policy). Confirm the getattr fallback is genuinely safe and that NO other trenni code dereferences a removed spawn field. wait_for is kept ("all_complete") — confirm that path still works.
- Does ANY trenni code construct a palimpsest JobSpec directly? B removed preparation_fn/publication_fn/workspace_fn from JobSpec, so a direct construction with those kwargs would TypeError. grep trenni for JobSpec usage.
- needs==[] scratch path: does context build + the interaction loop run correctly when the workspace is a plain non-git scratch dir? Is there any remaining git.Repo(workspace) / base_sha assumption on the no-needs path that would throw? Is the scratch dir cleaned up in finalize?
- Run the FULL suite + each package; report any real failure or latent breakage. isReal=true only for verified defects with exact file + fix.` },

  { key: 'migration-legacy-hygiene', prompt: `${COMMON}

FOCUS: migration completeness + legacy-removal completeness + design fidelity.
Check:
- trenni prune completeness: any dangling import/reference to a PRUNED module (supervisor/isolation/podman/pasloe/control_*/workspace_manager/observation_*/etc.)? Any dead code left behind (e.g. state.py ControlPlaneFinalizeState holding a dead subprocess handle)? Are the trenni.event_bus/event_log SHIMS an acceptable choice or should the migrated trenni TESTS import palimpsest.job.* directly and the shims be deleted? (flag as a hygiene finding, your call on severity).
- The spawn_handler on_fail/cancel_siblings code path: per mechanism-not-policy (cancel_siblings is REJECTED policy) the right end-state is to REMOVE that dead branch, not just getattr-guard it. Flag this as a cleanup with a concrete diff.
- legacy-removal completeness in palimpsest: grep for any ORPHANED reference to preparation_fn / publication_fn / workspace_fn / setup_workspace / _stage_interaction_and_publication outside tests. stages/preparation.py and stages/publication.py were KEPT — verify they are still genuinely used (by tests or a capability) and not now fully-dead modules that should also go.
- design fidelity: needs==[] == scratch/no-capability matches the 'workspace is vestigial for a repo-less role' design — confirm it does NOT secretly still create a git workspace anywhere. Single capability pipeline (setup*→context→interaction→finalize*) is the only path now — confirm no second path survived.
- Report findings; isReal=true for genuine issues with exact file + fix.` },
]

phase('Review')
const reviews = await parallel(LENSES.map(l => () => agent(l.prompt, { label: `review:${l.key}`, phase: 'Review', model: 'sonnet', effort: 'high', schema: FINDINGS_SCHEMA })))
const real = reviews.filter(Boolean).flatMap(r => (r.findings||[]).map(f => ({...f, lens: r.lens}))).filter(f => f.isReal && f.severity !== 'low')
log(`Review done. real high/medium findings = ${real.length}`)

let fix = null
if (real.length > 0) {
  phase('Fix')
  const FIX_PROMPT = `Fix the confirmed review findings on the UNCOMMITTED integrated change in ${REPO} (thin-trenni migration + palimpsest legacy removal), or dismiss with reason if wrong. Keep changes minimal. Then re-verify: cd ${REPO} && uv run pytest -q (must stay green: ~419 passed) AND per-package trenni/palimpsest/contracts. Do not commit. Findings:\n${JSON.stringify(real, null, 2)}`
  fix = await agent(FIX_PROMPT, { label: 'fix:trenni-legacy', phase: 'Fix', model: 'opus', effort: 'high', schema: FIX_SCHEMA })
}

return {
  ok: true,
  reviewSummaries: reviews.filter(Boolean).map(r => ({ lens: r.lens, summary: r.summary })),
  realFindings: real,
  fix,
}
