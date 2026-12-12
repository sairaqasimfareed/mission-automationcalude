# Remaining Gaps

Actionable register, derived from `docs/IMPLEMENTATION_STATE.md`. Ordered
by leverage (cheapest/most-unblocking first within each phase), not by
the master prompt's section numbers. A gap moves out of this file (not
just gets marked done) once its row in `IMPLEMENTATION_STATE.md` says
Done and it has tests.

## Phase 1 - Approval runtime & decision history

- [x] **Approval runtime gating.** Done via `ApprovalGateService`
      (`src/services/approval_gate_service.py`), wired into
      `ContentIntelligencePipeline` for its 6 stages with a matching
      named decision point. `run_all()` stops at the first pending gate
      and the pending state persists on `VideoJob.content_decisions`,
      surviving a restart. `MediaGenerationPipeline` gating is **not**
      included - it has no matching named decision points in
      `ApprovalPolicyConfig` today and was out of scope for this pass.
      Idempotent skip-on-re-run for `run_all()` is a separate, deferred
      concern (see note below).
- [x] **Decision history.** Every gated stage appends a
      `ContentDecisionRecord`; resolving one appends a new record
      rather than mutating the pending one. Approval History GUI card
      added to `ContentStudioView` (newest first, Approve/Reject wired
      to `ContentIntelligencePipeline.resolve_approval()`).

**Stale note, corrected 2026-09-08 (MRA-PRE-4):** this originally said
`run_all()` always restarts from stage one on re-entry, deferring
idempotency as a separate concern. Direct inspection of the current
`ContentIntelligencePipeline.run_all()` shows this was fixed at some
later point in this project's history without this note being
updated: every stage is now guarded (`if job.<artifact> is None:
job = self.run_<stage>(job)`), including the terminal Script Lock
step, whose own comment states the intent directly - *"Guarded on
job.script_lock is None so a second run_all() call on an
already-locked job stays a true no-op, matching this method's own
idempotency guarantee."* No code change made here; this note was
simply describing behavior the code no longer has.

## Phase 2 - Readiness & typed blockers

- [x] **Typed `Blocker` model.** `src/models/blocker.py`: `Blocker`
      (`code`, `stage`, `severity`, `message`, `affected_artifact`,
      `retryable`, `recovery_action`), `BlockerCode`, `BlockerSeverity`.
- [x] **`ProductionReadinessService`.** `src/services/production_readiness_service.py`
      evaluates one `VideoJob` into a `ProductionReadinessReport`
      (`BLOCKED`/`READY_FOR_RENDER`/`READY_FOR_FINAL_EXPORT`/`COMPLETED`
      + a list of `Blocker`s), covering script/scenes/pending approval
      gates (reuses `ApprovalGateService.all_pending`)/per-scene asset
      readiness/audio timeline/video timeline/render result/policy
      report. Wired into Quality Center's new "Production readiness"
      card (`src/desktop/views/quality_center_view.py`) - the existing
      "Post-render checklist" card is left as-is since it covers
      genuinely different downstream artifacts (SEO/thumbnail/final
      export) the readiness service doesn't model.
- [x] **Retrofit `AssetModuleFailure`.** `ProductionReadinessService.
      _asset_blockers` converts a scene's `active_failure` into a
      `Blocker` (recoverable → WARNING, unrecoverable → BLOCKING),
      reusing `AssetModuleFailure.message`/`.recoverable` rather than
      replacing the model.
- [ ] **Retrofit `MediaGenerationPipeline`/`ContentIntelligencePipeline`'s
      bare `RuntimeError` messages onto `Blocker`.** Deliberately not
      done in this pass - both pipelines' `run_*` methods raise on
      missing prerequisites and the GUI already catches
      `(RuntimeError, ValueError)` and displays the message
      (`_handle_run_ci_stage`, `_run_stage`), with real test coverage
      of that behavior. Converting these to return/raise `Blocker`-
      shaped errors touches every stage method in both pipelines plus
      their GUI call sites and error-path tests - a larger, riskier
      change than fits this phase. `ProductionReadinessService` already
      reports the same "missing prerequisite" conditions independently
      (e.g. `SCRIPT_NOT_GENERATED`, `TIMELINE_NOT_BUILT`) via its own
      inspection of `VideoJob` state, so the readiness signal exists
      today even though the exceptions themselves aren't yet
      `Blocker`-typed.
- [ ] **Wire `ProductionReadinessService` into Render/Clip workspace
      readiness indicators**, not just Quality Center - those views
      currently derive their own "is this scene/render ready" logic
      locally.

## Phase 3 - Selective invalidation

- [x] **Formalize the invalidation matrix** (in both code and
      `docs/ARCHITECTURE.md`) for: script change, scene replacement,
      audio regeneration - the three examples in the master prompt.
      `InvalidationService` (`src/services/invalidation_service.py`),
      matrix documented in `docs/ARCHITECTURE.md`.
- [x] **Extend the pattern to scene plan / asset / audio / timeline /
      render.** Wired into `ContentIntelligencePipeline.run_revision`
      (script change), `BulkStockAssignmentService`/
      `BulkClipIngestionService` (scene replacement), and
      `MediaGenerationPipeline.run_voice/.run_music/.run_sound_effects`
      (audio regeneration). `StaleArtifact` records feed
      `ProductionReadinessService` as `BLOCKING` blockers, so staleness
      is visible in Quality Center without a separate GUI surface.
- [x] Regression tests per dependency path. `tests/test_invalidation_service.py`
      (10 tests: one per trigger's marking behavior, the `video_clips`/
      `audio_timeline` same-call exclusions, no-op/dedup cases,
      `is_stale`/`clear_stale`).
- [ ] **`render_result` staleness is never cleared.** Every other
      wired field (`scenes`, `scene_asset_states`, `video_clips`,
      `video_timeline`, `audio_timeline`) has a `clear_stale()` call at
      the point it's regenerated; the render pipeline
      (`RenderOrchestratorService` and friends) does not, so a
      `render_result` marked stale by a scene replacement or audio
      regeneration stays flagged stale even after a successful
      re-render. Deliberately deferred - the render pipeline is the
      one subsystem with real checkpoint/resume machinery and higher-
      risk to touch without a focused pass of its own.
- [ ] **`AssetPipelineStage` (the render pipeline's own asset-
      resolution stage, `src/pipeline/asset_stage.py`) does not call
      `InvalidationService`.** It's the *initial* asset-resolution
      path for a fresh render run, not a "replace an existing scene"
      path, so in practice it rarely has anything downstream to
      invalidate yet - but this hasn't been verified with a test, and
      the exclusion is a judgment call, not a proven-safe one.

## Phase 4 - Unified production audio hardening

- [x] **"Generate All Audio"** - `MediaGenerationPipeline.run_all_audio()`
      coordinates voice/timeline/music/SFX as one action, reusing
      whatever is still valid and reporting each component's outcome
      individually (`AudioGenerationSummary`) rather than failing
      atomically. Wired into Production Audio's GUI.
- [x] **Bind narration to the exact approved script identity/version.**
      `VideoJob.voice_script_version` is set from
      `ScriptVersionHistory.current_version.version_number` whenever
      `run_voice` succeeds; `run_all_audio`'s voice-reuse check compares
      it against the job's *current* version, so a script revision
      correctly forces a voice regeneration even though `run_revision`
      doesn't touch `job.voice_status` directly.
- [x] **`ManualAudioRequirement`** (`src/models/manual_audio_requirement.py`)
      - an unconfigured music/SFX provider now produces an explicit,
      persisted requirement (deduplicated across repeat calls) instead
      of only a transient exception message, and unfulfilled ones
      surface as `BLOCKING` blockers via `ProductionReadinessService`.
      **Not implemented:** any GUI affordance to mark a requirement
      `fulfilled` with a `provided_file` - the model and readiness
      wiring exist, but nothing in the app sets those fields today, so
      a manually-supplied file has no way to actually clear the
      blocker short of editing the project JSON by hand.

**Bugs found and fixed while building this** (not part of the original
Phase 4 scope, but directly blocked it): `run_voice` called
`VoiceTimelineService.attach_many(..., replace=False)`, which raises
`ValueError` if called a second time on a job that already has voice
tracks - meaning simply clicking "Generate voiceover" twice already
crashed, before any Phase 4 code existed. `run_music`/
`run_sound_effects` had no duplicate-guard at all and would silently
accumulate a second music track / duplicate SFX cues on a second call.
Fixed by making all three replace their own prior output for the same
scope (per-scene for voice, whole-timeline for music/SFX) instead of
only ever appending. Also: an earlier version of the Phase 3
invalidation matrix incorrectly marked `video_timeline` stale on audio
regeneration; `run_all_audio`'s reuse-detection surfaced this
immediately (a second call would never reuse the timeline). Fixed in
`docs/ARCHITECTURE.md`'s matrix and `invalidation_service.py` - see
that file's audio-regeneration row.

## Phase 5 - Final Preview

- [x] `FinalPreview` model bound to an exact render identity.
      `src/models/final_preview.py` + `FinalPreviewService`
      (`src/services/final_preview_service.py`), bound via the
      `RenderIdentityService` built for this phase (see Phase 6 below -
      done early, out of order, because Final Preview cannot function
      without it).
- [x] APPROVE_FINAL / RETURN_TO_EDITING / REPLACE_SCENE /
      REGENERATE_AUDIO actions, each persisted (append-only on
      `VideoJob.final_previews`, matching `content_decisions`/
      `script_version_history`), each able to invalidate the current
      approval when the render changes - `FinalPreviewService.is_current()`
      recomputes the identity fresh and also checks
      `InvalidationService.is_stale(job, "render_result")`; an
      approved-but-stale preview surfaces as a `BLOCKING` blocker via
      `ProductionReadinessService`. REPLACE_SCENE/REGENERATE_AUDIO are
      recorded as stated intent only - the actual work happens through
      Clip Workspace/Production Audio, which already call
      `InvalidationService` themselves.
- [ ] **Deliberate design gap, not yet resolved**: `FinalPreviewAction`
      is its own vocabulary, separate from `ApprovalGateService`'s
      `HumanApprovalAction`. Reusing Phase 1's approval infrastructure
      was considered and rejected - REPLACE_SCENE/REGENERATE_AUDIO are
      workflow re-entry commands, not approve/reject/changes-requested
      outcomes, and forcing them into that vocabulary would have blurred
      its generality across every other decision point. Worth revisiting
      if a future decision point needs the same shape.

## Phase 6 - Render identity & asset provenance

- [x] **Deterministic render identity**: `RenderIdentityService`
      (`src/services/render_identity_service.py`) - SHA-256 over video
      timeline identity + audio timeline identity + render settings.
      **Output identity is deliberately not hashed** - the identity
      must be computable from inputs alone (before a render exists), and
      hashing the actual output file's bytes would require file I/O this
      service has no need for; the produced `output_file` is recorded
      separately on `FinalPreview` instead of folded into the hash.
- [x] **Unified asset provenance, reconciled rather than duplicated.**
      Audited every field the spec's provenance model asks for against
      what already exists: `asset_id`/`created_at` already exist on
      every model (`MissionBaseModel`); `provider`/`source` already
      exist as `VideoClip.provider`/`.source_type`; `original_request`
      is already covered by `VideoClip.prompt` and
      `SceneAssetState.local_search_query`/`.stock_search_query`.
      `project_id` isn't needed per-asset (assets aren't referenced
      outside their containing job). Only 3 fields were genuinely
      missing, added to `VideoClip`: `scene_id` (wired into
      `SceneAssetVideoClipBuilderService.build_clips`), `checksum`
      (`AssetProvenanceService.compute_checksum()`, SHA-256), `qc_status`
      (`AssetQCStatus`, `src/models/asset_provenance.py` - defaults
      `PENDING`, nothing sets it further since no automated QC pipeline
      exists yet). No separate `AssetProvenance` model was built - once
      the 3 gaps were filled, a second model would only have duplicated
      fields that already exist, which is exactly what this item asked
      *not* to do.
- [ ] **`source_version` was deliberately not added.** Tracking how
      many times a scene's asset has been replaced needs
      session-spanning state (it can't live on a freshly-rebuilt
      `VideoClip`, since `build_clips()` reconstructs the whole list
      from scratch every call) - it would belong on `SceneAssetState`
      instead, which already persists across rebuilds. Not built this
      pass; flagged rather than silently dropped.
- [ ] **Checksum computation is not automatic.** `build_clips()`
      rebuilds the *entire* clip list from scratch on every bulk
      reassignment (not just the changed scene); hashing every ready
      video file synchronously on the GUI thread on every such call
      risked real, noticeable freezes for larger asset libraries -
      there is no background-threading in this desktop app today (see
      Phase 9). `AssetProvenanceService.compute_checksum()`/`.annotate()`
      are real and tested but only callable on demand, not wired into
      the hot path.

## Phase 7 - Budget gating beyond LLM calls

- [x] Extend `ProviderBudgetService.check_request()`/`.reserve()`/`.release()`
      gating to voice/music/SFX/stock provider calls.
      `MediaGenerationPipeline.run_voice/.run_music/.run_sound_effects`
      and `StockAcquisitionService.acquire()` all gate the same way:
      opt-in `budget_service` + a `*_profile_id`/`profile_id` at
      construction, `estimated_cost_usd` on the call (defaults `0.0` -
      never blocks, never reserves, so every pre-Phase-7 caller and
      test is unaffected). Check→reserve before the provider call,
      release on any failure path, left reserved on success.
      `StockAcquisitionService` reports a block as a structured
      `AssetModuleFailure` (new `AssetFailureReason.BUDGET_EXCEEDED`)
      rather than raising, matching that service's existing
      typed-result convention; `MediaGenerationPipeline` raises
      `RuntimeError`, matching its existing convention.
- [x] ~~Delete the dead empty file `src/services/provider_budget_service.py`~~
      Done in Phase 0 - it was genuinely empty and unimported; the real
      implementation lives in `src/services/budget/`.
- [ ] **No real cost-estimation source exists yet for any of these four
      providers.** Gating is real and tested, but it only actually
      engages when a caller supplies a genuine `estimated_cost_usd` -
      today, nothing in the codebase computes one (no ElevenLabs
      character-count pricing, no stock-provider per-download cost).
      `run_all_audio()` and the GUI's "Generate all audio"/Clip
      Workspace call sites all still call these methods with the
      default `0.0`, so budget gating is wired but dormant until a
      real pricing/estimation layer is built on top - a separate,
      larger feature this phase didn't attempt.
- [ ] **`ProviderRegistry`/`ProviderProfile` are not wired to these
      four services' actual provider objects at all today.** Gating
      requires a caller to explicitly pass a `profile_id` string; there
      is no `ProviderSelectionService`-driven resolution from "the
      voice provider this job is configured to use" to "the matching
      `ProviderProfile` in the registry" for these categories - that
      bridge (between the Provider Center's profile system and the
      simpler `providers: list[...]` abstraction `VoiceGenerationService`/
      `MusicGenerationService`/`SoundEffectGenerationService`/
      `StockAcquisitionService` use) doesn't exist. Building it would
      let a configured budget apply automatically instead of requiring
      a caller to know and pass the right profile id by hand.
- [ ] **Found while auditing this area, unrelated to Phase 7's own
      scope but directly in the files touched:** `tests/test_provider_budget_service.py`
      and the entire pre-existing stock-acquisition test suite
      (`tests/test_stock_acquisition_service.py`,
      `tests/test_scene_stock_acquisition_workflow.py`,
      `tests/test_stock_acquisition_request.py` - ~716 lines total)
      were module-level print-scripts with zero `def test_` functions,
      not real pytest tests - pytest imports and "passes" them
      trivially regardless of whether their assertions hold, since a
      failed `assert` during import surfaces as a collection error,
      not a normal test failure, and nothing distinguishes one
      scenario from another. `test_stock_acquisition_service.py` was
      rewritten into 12 real, isolated pytest tests as part of this
      phase (needed real coverage of the exact service being changed);
      the other three files are unchanged - `test_provider_budget_service.py`
      is flagged as a separate task, the two `test_scene_*`/
      `test_stock_acquisition_request.py` files are not.

## Phase 8 - Dry-run as an explicit execution mode

- [x] Introduce a `DRY_RUN`/`LIVE`/`MIXED` enum (`ExecutionMode`,
      `src/models/advanced_settings.py`), wrapping (not replacing)
      `AdvancedSettings.dry_run: bool` for backward compatibility. A
      `model_validator` reconciles whichever field a caller explicitly
      set (via `model_fields_set`) and derives the other; setting both
      to contradictory values (outside `MIXED`, which has no boolean
      equivalent) is rejected. Old serialized project files with only
      `dry_run` load correctly and derive `execution_mode`.
- [x] `MIXED` allows a per-provider live/dry-run mix.
      `provider_execution_overrides: dict[ProviderCategory, ExecutionMode]`
      + `resolve_execution_mode(category)`: explicit per-category
      override beats the global mode; an unlisted category under
      global `MIXED` resolves to `DRY_RUN` (safe by default - this was
      a real bug caught by its own test during development, where the
      first implementation returned the literal `MIXED` value instead).
      Wired into `ProductionApplicationFactory`'s music/sound-effect
      dry-run-provider fallback - the one place in the codebase that
      actually constructs real-vs-dry-run provider instances - with
      tests proving MIXED mode resolves the two categories
      independently (`test_mixed_mode_resolves_music_and_sound_effects_independently`).
- [ ] **Not wired beyond the provider factory.** `render_orchestrator_service.py`,
      `runtime_configuration_loader.py`, `startup_diagnostics.py`, and
      `settings_view.py` all still read the plain `dry_run` boolean
      directly rather than `execution_mode`/`resolve_execution_mode()`.
      This is safe (the field stays correctly synced) but means MIXED
      mode's per-category granularity is only visible to
      `ProductionApplicationFactory` - the render engine selection,
      LLM-provider bootstrapping, and GUI settings display all still
      only see the collapsed boolean. Deliberately scoped out: none of
      those are genuinely "one provider among several categories" the
      way music/SFX are, so the leverage of wiring them was lower.

## Phase 9 - GUI: project header & recovery UX (Done)

- [x] Persistent cross-tab project header (Project Name / Mode / Current
      Stage / Approval Mode / Next Approval / Quality State / Budget
      State / Automation State / Readiness State) reading only from
      canonical backend state (`VideoJob` + `ProductionReadinessService`)
      via `ProjectHeaderService`, wired into `ProjectWorkspaceView`.
- [x] Recovery UX for voice/music/render/content-intelligence failures:
      `show_recoverable_error()` (`src/desktop/recovery_dialog.py`) offers
      a real Retry action (re-runs the exact handler/stage that failed)
      instead of a dismiss-only `QMessageBox.warning`, across all 6
      workspace views. Deliberately *not* the same per-`AssetFailureReason`
      classified recovery `AssetModuleFailure` offers - these call sites
      only ever have a raw exception message, not a classified reason, so
      per-reason recovery options (choose a different provider, etc.)
      remain a real, larger gap: adding them honestly would require each
      of `MediaGenerationPipeline`/`RenderOrchestratorService`/
      `ContentIntelligencePipeline` to classify its own failures into a
      typed reason first, which none of them do today.

## Phase 10 - CI, pre-commit, and testing gaps (Done)

- [x] `.github/workflows/ci.yml`: ruff → black --check → mypy → pytest on
      every push/PR to `main`, Python 3.13, with ffmpeg + headless Qt
      system libs installed so no test needs to be excluded. Fixing this
      surfaced and fixed two real gaps: `requirements.txt` was missing
      `anthropic`/`openai`/`google-genai`/`google-auth` (the real LLM
      provider SDKs actually imported at runtime); `ruff check .` failed
      repo-wide on 153 pre-existing `UP042` findings for this codebase's
      deliberate `class X(str, Enum)` convention, now formalized as an
      ignored rule in `pyproject.toml` instead of silently red CI.
- [x] `.pre-commit-config.yaml` (ruff --fix, black, trailing-whitespace/
      end-of-file-fixer/check-merge-conflict/large-file-guard hooks).
- [x] Restart tests for content-intelligence stages
      (`tests/test_content_intelligence_pipeline_restart.py`): a real
      `JsonJobStore` round-trip through a *fresh store instance*
      (simulating a process restart, not a same-instance cache hit)
      preserves every artifact, lets a fresh pipeline instance resume the
      next stage, and preserves a pending approval decision.
- [x] Formal invalidation-matrix regression tests
      (`tests/test_invalidation_matrix_wiring.py`): drives the 4 real
      call sites (`ContentIntelligencePipeline.run_revision`,
      `BulkStockAssignmentService`, `BulkClipIngestionService`,
      `MediaGenerationPipeline.run_voice/.run_music/.run_sound_effects`)
      end to end and asserts on `job.stale_artifacts` - proving the
      wiring itself, not just `InvalidationService`'s own matrix logic
      (already covered by `test_invalidation_service.py`).
- [x] One true golden-path end-to-end test: `test_full_pipeline_reaches_final_export`
      (already existed, covering create→research→script→originality→
      scenes→render→assets→SEO→thumbnail→export) extended with Final
      Preview creation and approval, closing the last named step the
      spec's golden-path wording called for. Content-intelligence
      approval gating ("approve") is deliberately not chained into this
      one test - it belongs to a separate pipeline stack
      (`ContentIntelligencePipeline`) with its own dedicated coverage;
      stitching both pipelines into one run would test an integration
      that doesn't exist in the real app.
- Found and fixed while auditing CI test coverage (not originally
  scoped, but directly blocking a green CI run):
  `tests/test_ffmpeg_capability_service.py` was a 4th instance of this
  session's recurring dead-print-script pattern (module-level code, bare
  asserts at collection time, zero real `pytest` test functions) -
  rewritten into 8 real tests, most gated behind a `skipif` when
  ffmpeg/ffprobe aren't on `PATH`.

## Unified workspace shell (Done - reshape only, one decision deferred)

- [x] Left sidebar nav replacing the top button row + a "Run / Resume"
      header action that jumps to whatever `ProductionReadinessService`
      already says is next (`ProjectWorkspaceView`). The persistent
      header itself was already done in Phase 9.
- [ ] **Deliberately deferred**: whether `ContentIntelligencePipeline`'s
      12 stages get promoted to top-level sidebar items (making it the
      one true content path and demoting the legacy `ContentPipeline`'s
      GUI flow) or the sidebar instead supports both flows per project.
      The user explicitly chose the lowest-risk option (reshape only,
      keep today's 7 destinations) rather than deciding this now - see
      `PROJECT_PROGRESS.md`'s entry for the full options considered.
- [ ] Real per-project budget tracking (a genuine dollar figure like the
      design doc's "$4.20 / $15", not the current `ManualAudioRequirement`
      -count proxy) - blocked on Phase 7's budget gating being extended
      from per-`ProviderProfile` spend to per-job spend, which is new
      backend work, not a GUI change.

## GUI-8 validation finding: monolithic full-suite pytest run hangs (Done)

- [x] Running the entire test suite as one `pytest tests/` process
      reproducibly hung. Reproduced twice independently (a full
      unscoped run stalling at ~24% for 9+ minutes with zero log
      output, confirmed via file-modify-time; a minimal 2-file
      reproduction with `test_desktop_app_integration.py` +
      `test_desktop_theme_and_icons.py`, 48 tests, hanging
      deterministically at the same point both times). See
      `docs/GUI8_VALIDATION_REPORT.md` for the original finding.
      **Root-caused and fixed (MRA-PRE-9 follow-up)**: `py-spy dump`
      against a live, reproduced stall showed the main thread genuinely
      blocked inside `QApplication.setStyleSheet()`/`setStyle()` (called
      by every `apply_theme()` call) - no GUI test anywhere ever
      explicitly closed its `MainWindow`, so top-level widgets
      accumulated without bound on the one shared, process-wide
      `QApplication` singleton every GUI test file's `qapp` fixture
      reuses, and Qt's own style-repolish pass over every current
      top-level widget is what the engine choked on. Fixed with a new
      `autouse` fixture in `tests/conftest.py`
      (`_close_leftover_qt_top_level_widgets`) that closes and deletes
      every leftover top-level widget after each test, using
      `QTest.qWait()` (real wall-clock event-loop pumping, not bare
      `processEvents()`) so the cleanup actually completes. Verified via
      two full, real, non-artificial runs: `test_desktop_app_
      integration.py` alone (15 passed) and the exact original GUI-8
      2-file repro together (52 passed, 0 failed, 0 errors, 2:27) - the
      identical combination GUI-8's own report documented as
      reproducibly hanging now completes cleanly.
      **One disclosed, lower-probability residual risk remains** (not
      reproduced in either real verification run, only under an
      artificially-forced adversarial repro used while developing the
      fix): a deeper, native-code-level Qt/PySide interaction when
      multiple `QThread.finished` signals from earlier tests all become
      deliverable in the same cleanup window - would need a native
      debugger (not just Python-level tooling) to fully diagnose. See
      `docs/MRA_PRE_9_FOLLOWUP_PYTEST_HANG_FIX.md` for the complete
      investigation and evidence.

## MRA-PRE-3 validation finding: scene duration doesn't reconcile against narration length (Done)

- [x] `ScenePlannerAgent.plan_from_generated_script()`/`_subdivide_segment()`
      (`src/agents/scene_planner/agent.py`) - the current, canonical
      content-intelligence pipeline's own scene planner - used to size
      each scene purely from `content_intelligence.scene_density_per_minute`/
      `average_visual_duration_seconds` (genre-policy numbers), with
      zero reconciliation against how long the narration text actually
      assigned to that scene takes to speak. Confirmed real via a real
      end-to-end run: a genre.documentary project produced 4 scenes
      totaling ~30 seconds of allotted scene time for a 600-second
      target project, and render's own `VoiceDirectiveValidationService`
      correctly refused with "Estimated narration duration exceeds the
      scene duration" - a working safety guard, but the canonical
      chain did not reach render (Phase 15 onward) as a result. See
      `docs/MRA_PRE_3_LIFECYCLE_AUDIT.md` for the original finding.
      **Fixed**: `_subdivide_segment()` now sizes each sub-scene as the
      LARGER of (a) a proportional share of the segment's own time
      budget weighted by that sub-scene's own estimated narration
      length (via `NarrationTimingService`, reused rather than a new
      rate constant), or (b) that sub-scene's own actual required
      narration duration - a hard floor, so a segment whose blueprint-
      assigned time span is genuinely too short for its own narration
      gets extended rather than having real speech silently squeezed
      into too little time. Genre density still governs sub-scene
      count and, when the original budget is sufficient, how it's
      shared between sub-scenes. **Proven fixed**: 2 new direct unit
      tests on `ScenePlannerAgent`
      (`test_plan_extends_duration_when_segment_budget_is_too_short_for_narration`,
      `test_plan_weights_scene_duration_by_narration_length_not_equal_split`
      in `tests/test_scene_planner_generated_script.py`), plus the
      original end-to-end regression tripwire
      (`test_content_intelligence_pipeline_scenes_pass_voice_validation_at_render`
      in `tests/test_desktop_app_integration.py`) confirming the exact
      "Estimated narration duration exceeds the scene duration" error
      no longer occurs.

## Follow-on finding: stock footage acquisition fails for a ContentIntelligencePipeline project at render (Done)

- [x] Discovered while confirming the scene-duration fix above: once
      that blocker was removed, the same end-to-end run
      (`test_content_intelligence_pipeline_scenes_pass_voice_validation_at_render`)
      progressed further but then failed at asset acquisition with
      "The selected stock footage could not be acquired." Root cause:
      a content-intelligence-pipeline scene's stock-candidate title is
      built from the scene's full `visual_prompt` text (150-200+
      characters), and `StockAssetStorageService._sanitize_filename()`
      never bounded length - combined with the project/scene path
      prefix this could exceed Windows' `MAX_PATH` (260 characters),
      making `shutil.move()` raise a real `OSError` (confirmed
      reproduction: a 194-character title produced a 278-character
      destination path). Fixed by adding `_MAX_SANITIZED_LENGTH = 80`
      to `_sanitize_filename()` in `stock_asset_storage_service.py`,
      and the identical latent pattern in `asset_storage_service.py`
      (manual uploads, lower real-world risk but same failure mode).
      Proven via a new, teeth-verified test,
      `test_a_long_title_still_produces_a_path_within_windows_max_path`
      in `tests/test_stock_asset_storage_service.py`.

## Follow-on finding: SEO/thumbnail generation unreachable for a ContentIntelligencePipeline project (Done)

- [x] Discovered immediately after the stock-footage fix above, in the
      same end-to-end run: render now succeeded, but
      `workspace.packaging._handle_generate_seo(...)` returned no
      package (`window._job_store.get_seo_package(job.id) is None`).
      Root cause: `SEOContextBuilder.build()` (shared by both SEO and
      thumbnail generation) only ever checked the legacy `job.script`
      field - `ContentIntelligencePipeline` never populates it, only
      `job.generated_script` (+ `job.script_lock` once locked) - so it
      unconditionally raised `ValueError`, caught and recorded to
      `job.errors` by `PackagingView._handle_generate_seo()`/
      `_handle_generate_thumbnail()`, never surfaced as a crash. Worse,
      **the Packaging workspace's own "Generate SEO package"/"Generate
      thumbnail" buttons were permanently hidden** behind "Requires an
      approved script." for every such project, since
      `PackagingView`'s own `script_approved` gate checked the same
      legacy field directly - not just an SEO-specific bug but a
      whole-workspace dead end for the pipeline real projects use
      (MRA-PRE-1 already confirmed this). Fixed by making
      `SEOContextBuilder.build()` accept either provenance (deriving
      `script_title`/`script_content`/`estimated_duration_seconds`
      from `job.generated_script.full_narration` and
      `target_duration_seconds` when present, requiring
      `job.script_lock is not None` as that pipeline's own "approved
      and frozen" equivalent), and factoring `PackagingView`'s gate
      into a shared `_script_is_approved()` helper with the same
      reconciliation. Proven via 2 new tests in
      `tests/test_seo_context_builder.py`
      (`test_build_returns_seo_context_for_a_content_intelligence_pipeline_job`,
      `test_build_raises_for_an_unlocked_content_intelligence_pipeline_script`)
      and by the full end-to-end regression tripwire now reaching SEO,
      thumbnail, and final export with zero errors.

## Follow-on finding: most test files use module-level `assert` instead of `def test_*` functions (MRA-PRE-5)

- [ ] Found while auditing provider/runtime failure-handling test
      coverage: **142 of 367** files matching `tests/test_*.py`
      (~39%) have zero pytest-discoverable `def test_` functions -
      real logic and real `assert` statements execute as a side
      effect of module import instead (the same pattern MRA-PRE-3
      first found in isolation for `test_stock_asset_storage_
      service.py`/`test_asset_storage_service.py`, now confirmed far
      more widespread via a full scan). A live teeth-check (deliberately
      broke a real assertion in `test_voice_generation_service.py`,
      ran pytest against just that file) confirmed this is **not
      silently invisible** - it correctly produces a collection error
      and nonzero pytest exit code, caught by this project's own
      already-established per-file/small-batch validation practice
      (see the GUI-8 full-suite-hang workaround). The real, disclosed
      cost: no individual test selection/filtering within these
      files, one early failing assertion masks every later assertion
      in the same file (Python's `assert` unwinds immediately, unlike
      independent `def test_*` functions), and any tooling that
      counts "collected test items" undercounts real coverage. A full
      `pytest tests/ --collect-only` confirmed 2449 real items and
      zero collection errors at the HEAD this was found on - a clean,
      directly-verified current baseline. Not fixed - a large,
      cross-cutting, mechanical migration across 142 files with real
      regression risk if rushed, correctly out of scope for a
      same-day patch. See `docs/MRA_PRE_5_PROVIDER_RUNTIME_FAILURE_
      AUDIT.md` finding 003 for the full evidence.

## Follow-on: broader GUI sweep for "long content" and "disabled/loading/error states" (MRA-PRE-7)

- [ ] MRA-PRE-7's own working scope named "long content" and
      "disabled/loading/error states" as real remaining gaps - neither
      was in GUI-6's own scoped slices (contrast, keyboard focus, tab
      order, high-DPI, minimum-size). MRA-PRE-7's actual pass this
      session targeted only the two concrete, already-diagnosed
      carry-forwards from MRA-PRE-2 (Google Flow attempt visibility,
      fixed; stale-artifact visibility, found to already work). This
      broader sweep - checking every workspace view handles very long
      text/lists gracefully and every async action has a real
      disabled/loading/error state, not just a happy-path render - was
      not attempted; it needs its own exploratory pass across each
      view, not a same-segment extension. See
      `docs/MRA_PRE_7_GUI_OPERATOR_WORKFLOW_AUDIT.md`'s own
      "Explicitly not covered in this pass" section.

## Deferred by user decision (2026-10-02)

- Render tab: separate "render video without audio" / "render with
  audio" actions (the staged video-only render and audio mux already exist
  in code, nothing calls them) and a chunk-length control. Open design
  question: display-only chunk count plus chunk-capable video-only render
  (recommended) versus a manual "scenes per chunk" setting.
- Removing subtitles from an already-rendered video is not possible;
  re-rendering is required. A subtitle-free master alongside the
  subtitled one was considered and not built.
- Stop/progress UI for the main Render button (needs cancellation support
  in `RenderOrchestratorService`).

## Open findings from the 2026-10-03 render pipeline audit

The audit's four findings (shared output path, stale variants after a
re-render, leftover stage files, stored duration) and the broad
`NotImplementedError` fallback are all fixed - see
`docs/IMPLEMENTATION_STATE.md`. Still open:

- Muse now has a 3s minimum single-clip length (2026-10-04, see
  `docs/IMPLEMENTATION_STATE.md`), so a one-word scene no longer yields a clip
  shorter than two 0.6s crossfades. Clips generated before that keep their
  length until regenerated. The editing rules'
  "transitions exceed the scene" check compares against the script's estimate,
  not the real clip length.
  Clip durations are stored as whole seconds, so Muse's exact trims are rounded.
- Chunk-split renders re-align Audio-tab audio with the same all-crossfade
  assumption as the unchunked path; the downstream chunk logic corrects the
  chunk-boundary hard cuts exactly as it does for the render's own audio.
- Not audited: filter-graph / chunk-boundary / audio-timing math
  (historically the most desync-prone area) - needs real-FFmpeg
  experiments, not code reading.
- `RenderPipelineStage.execute_video_only()` and the chunked-render
  composite path were not given the per-project output directory or the
  real-duration probe; nothing calls the former, and the latter shares
  `render()`'s own output handling.
- Reference-image continuity: identical references are not de-duplicated
  before attaching (subjects that first appear in one scene share one
  extracted frame), and the attach check uses `.first`, so it cannot
  confirm the Nth attachment. Not yet changed - needs a live Flow check.

## Known limits of the 2026-10-06 live findings

- Places' references are never refreshed automatically and the first-extraction location
  picker still cannot tell a place from an object or an overlay: the Remedy Kitchen reference
  is a jar close-up and every Kitchen scene came out as that jar. A better pick needs object or
  text-overlay detection, or an optional manual choice.
- Characters seen only together (Adults and Children share one frame) still share a
  reference; telling people apart in a frame is not built.
- Wardrobe is not carried: the reference carries a face, so an adult wore different clothes
  in scene 9 than in scene 3. Prompts do not yet state the wardrobe.
- Muse text overlays: the generator added an unwanted text panel (scene 5) and an infographic
  with AI-written text including a claim not in the script (scene 6). There is no check for
  on-screen text in generated clips. (2026-10-07: graphic scenes are now prompted with an
  exact-text-only rule and can be switched to live footage, but the generator may still
  ignore either; the generated text is still not checked.)
- Project look (lighting / colour palette / camera feel) is only as good as the generator's
  obedience to it; it is repeated word-for-word in every prompt but nothing verifies the
  clip matched it. Projects compiled before it existed need "Save project look" (or a
  prompt recompile) to pick it up.
- "Show as live footage" uses the project's main place (a LOCATION with a reference); a
  project with no place reference gets live-action framing and the look but no picture.
- Scroll preservation covers the seven job tabs only. Providers, Voices, Settings,
  Dashboard and the Flow/Muse panels rebuild lists rather than card stacks and were
  not changed; if one of them jumps to the top it needs `keep_scroll_on_refresh`.
  Confirmed in the offscreen tests, not yet re-checked by hand in the running app.
- **Aspect ratio (16:9 / 9:16) chosen when a project is created - BUILT 2026-10-07 (see
  IMPLEMENTATION_STATE); what is left is listed at the end of this item.** (Original
  request and findings follow.) The New Project form has only a
  Platform dropdown; output is fixed at 1920x1080 and prompts say nothing about the shape.
  Wanted: after choosing the platform, offer 16:9 or 9:16 (stored on the project, default
  16:9); for 9:16 every clip prompt gets an explicit vertical sentence, for 16:9 nothing is
  added (it is Muse's default).
  *Muse findings (operator's own tests, files inspected 2026-10-07):* a bare "Resolution
  9:16." tag at the end of a prompt came back as a 16:9 picture with blurred bars top and
  bottom. Asking explicitly, in words, for no crop / no letterbox / no blurred bars returned
  a true native vertical clip: 720x1280 (Muse's normal clips are 1280x720), 8.0 s, full
  frame, sharp; the 8 s duration was obeyed. Three clips so far (a close-up, a regenerated
  close-up, an infographic) with the sentence AT THE END of the prompt:
  `Vertical 9:16 portrait video, true full-frame vertical composition, no crop, no letterbox,
  no blurred bars. Compose natively for vertical: main subject centered and fully inside the
  frame.` (operator confirmed this exact sentence works in Muse.) What the operator called "cropped" was composition (a face cut by the frame edge),
  fixed by the "centered and fully inside the frame" half. Muse's own chat claims about its
  output are not reliable (it said "nothing cut at the edges" while a hand still ran off the
  frame) - judge the file. Not yet known: whether it holds in a fresh chat (the app returns
  to the same long Muse chat before each submit, so Muse may remember the instruction).
  *Also needed:* shot planning told the ratio so compositions suit a tall frame ("balanced
  two-shot", "symmetrical" are 16:9 words); a 1080x1920 timeline, portrait title card and CTA
  end card, subtitle placement, portrait thumbnail; Flow should set its own aspect-ratio
  control (its automation can already click it) instead of using prompt wording; the
  export-variant card stays exactly as it is, offering both resolutions (operator
  decision 2026-10-07); changing the ratio after clips exist must warn and invalidate them. Related: the
  graphic-scene text rule is still not sent, and the 9:16 infographic repeated the problem
  (added "safely", dropped "modestly", an invented "Source:" line and a "Trusted Info" badge).
  *Left to do after the build (updated 2026-10-07, "small known gaps" pass):* the shape
  cannot be changed after creation (there is no such control), so the planned "warn when it
  changes" became a Clip check finding instead - BUILT: a clip whose orientation is not the
  project's (e.g. a landscape clip in a 9:16 project) is flagged `WRONG_SHAPE`. Subtitles in
  a vertical frame - BUILT: long lines are now broken into rows
  (`subtitle_line_wrap.py`; a line used to run edge to edge). Stock / manual / wrong-shape
  clips - BUILT: fitted, not stretched (`clip_fit_policy.py`). Still open: Flow's "9:16"
  click is unverified against the live product; the sentence is unproven in a fresh Muse
  chat. (The portrait thumbnail shape was dropped as a gap by the operator, 2026-10-08.)
- **AI-written claims on infographic (graphic) scenes** (found 2026-10-07; plan step 1 BUILT
  the same day - the text rule is now in the prompt - steps 2 and 3 not built). The graphic-scene text rule exists on the stored
  prompt but is never sent, so Muse writes its own text. Remedy and the 9:16 test infographic
  both showed it: "safely" where the narration said "can be given", "modestly" dropped from
  "modestly reduce nighttime coughing", "Strongest clinical evidence" for "most of the
  stronger evidence", an invented "Source: Pediatric medical guidelines & clinical trials"
  line and a "Trusted Info" badge, "5ml" labels on icons - on medical content. Plan, in order:
  (1) send an explicit text rule for graphic scenes at the end of the prompt, next to the 9:16
  sentence, e.g. `On-screen text rule: use only the words of this narration: "<narration>".
  You may arrange them as a headline and short points, but add no other words: no sources,
  citations, badges, "trusted" labels, numbers, labels on icons, or stronger wording. Keep the
  narration's own qualifiers such as "can", "may" and "modestly".` - test it first on the
  9:16 infographic scene and compare; (2) flag graphic scenes in the Clip check as "check the
  on-screen text yourself" (human check, no new software); (3) only if Muse still adds
  claims: OCR the generated clip and compare it with the narration (needs an OCR tool bundled
  in the installer), or, for medical topics, draw the infographic text ourselves and use Muse
  for the background only (safest, biggest build). Scenes that are not graphics are left
  alone - the operator likes on-screen text there.
- **To build - from the 2026-10-07 Remedy render review** (operator asked for these to be
  tracked here; none is built):
  1. BUILT 2026-10-07 (see IMPLEMENTATION_STATE; one frame per clip, not several per clip) -
     "Choose another frame" picker for a character's or place's reference: show several
     candidate frames and let the operator pick one. Today "Pick reference again" only
     re-runs the automatic choice.
  2. BUILT 2026-10-07, NOT yet tried against the live ElevenLabs account (see
     IMPLEMENTATION_STATE; Project settings > Background music) - One continuous music track per video instead of several separately generated pieces
     joined with 1 s fades (a piece can decay to near-silence before its slot ends).
  3. BUILT 2026-10-07 (see IMPLEMENTATION_STATE; mild nudge only, measured on demand) -
     A shared colour grade / shot-to-shot colour matching across scenes (see the locked
     editing list).
  4. Regenerate the clips with picture problems: scene 5's leaked "Evidence-Based Benefits"
     panel, scene 15's mother and baby (different look, no baby reference), the woman who
     changes between scenes. Needs credits and the characters-and-places form.
  5. BUILT 2026-10-07 (see IMPLEMENTATION_STATE; the export-variant end-clip join could still
     reuse it) - Fast title-card join. `TitleCardPrependService` joined the title card with FFmpeg's concat
     FILTER, which re-encodes the whole finished render (libx264 medium, crf 20) to add a few
     seconds at the front - slow on this machine (the video pass alone took 28 min). It was
     chosen because a stream-copy join of mismatched files once silently cut the audio short.
     Planned: re-encode only the title clip to the main video's real settings (read with
     ffprobe: size, frame rate, pixel format, profile, audio rate/channels), join with the
     concat demuxer and `-c copy` (+faststart), then verify - total length, audio and video
     stream lengths, and a decode of a few seconds around the seam - and fall back to today's
     full re-encode if any check fails. Risks discussed: a join that passes the length check
     but glitches at the seam or in some hardware players, a small audio click where two copied
     AAC streams meet; the main render is never touched and the fallback keeps today's quality.
     Needs real-FFmpeg tests. The export-variant end-clip join could reuse it later. (Written as planned; the build is recorded in IMPLEMENTATION_STATE.)
  6. BUILT 2026-10-07 (see IMPLEMENTATION_STATE; only the optional voice lead-in is left) -
     Room between scenes - a per-genre hold after each narrated line. Clips are sized to the
     narration (rounded up to the provider's lengths), so there is no designed pause between
     scenes, only accidental slack (the trailing silence in each voice file, the round-up,
     Muse's 3 s floor); genre only changes the pause style inside a line. Planned: the clip
     runs a little longer than the line before the next scene - about 0.3-0.5 s for
     medical/reaction/comedy, 0.8-1.2 s for horror/storytelling/survival, longer after reveal
     lines, dropped when the line already fills a clip to the provider maximum - plus an
     optional 0.2-0.3 s voice lead-in after the cut. No extra credits (Muse always generates
     10 s and trims; Flow clips are already 4/6/8 s); a Remedy-sized video grows by roughly
     5-10 s. Open: fixed numbers or settable per project. Touches clip sizing for both Flow
     and Muse and the audio timeline offsets; needs tests across both providers. (Written as planned; the build is recorded in IMPLEMENTATION_STATE.)
  7. BUILT 2026-10-07 (see IMPLEMENTATION_STATE) - uploaded watermark image looks like a
     picture overlay and starts at the wrong moment
     (reported 2026-10-07 on Remedy's export variant). Cause in `ExportVariantRenderService.
     _watermark_image_clause`: the image is overlaid at full opacity at a fixed share of the
     frame width, and the overlay is enabled `between(t,0,...)` - by design "visible from the
     first frame" (the text watermark's 4 s hook-skipping delay was deliberately not applied to
     an uploaded image). When the variant is made from a render that already has the opening
     title card, the watermark therefore shows over the title card. Wanted: it should look
     like a watermark (semi-transparent, small, in a corner - an opacity setting) and start
     when the title card ends (title-card length known from the title-card clip/service), not
     at t=0. (Written as the request; the build is recorded in IMPLEMENTATION_STATE.)
  8. BUILT 2026-10-07 (see IMPLEMENTATION_STATE; the caption-style and old-variant limits
     were fixed 2026-10-08; a render made before the lines were kept still has to be rendered
     once more) - Subtitle burning option on all three renders (requested 2026-10-07; the earlier "run
     combinations / one button for everything" wish was dropped - the renders stay separate
     buttons as they are). Today subtitles are burned only inside the main render
     (`render_stage` -> `PostRenderSubtitleBurnService`, the Render tab's subtitle toggle), so
     the title-card render and the CTA/watermark (export-variant) render have no subtitle
     option, and wanting subtitles on a video that is already rendered means re-rendering it.
     Wanted: a subtitle burn option on each of the three - main render, title-card render and
     CTA render - that burns the project's subtitles (current caption style) at that point,
     without touching the original file. Interacts with item 5 (each pass re-encodes today) and
     item 7 (the watermark must start after the title card). (Written as the request; the build is recorded in IMPLEMENTATION_STATE.)
  9. **Auto-generated project look and characters/places, picked or discarded by the
     operator - BUILT 2026-10-07 (see IMPLEMENTATION_STATE); still to do: the face-based
     detector below, and trying it on a real project.** Original request: (raised 2026-10-07; the operator cannot fill the two forms in Content
     Studio > Production handoff by hand, so they must not start blank; not built). Behaviour
     wanted: the app proposes entries on its own and each one can be accepted or discarded;
     typing one by hand stays possible but is no longer the main route.
     - Project look: candidate looks (lighting / colour palette / camera feel) shown as cards
       with Use / Discard - from the genre's ready-made looks and, once clips exist, measured
       from the generated footage (brightness, colour warmth, saturation written as words).
       Deterministic, free. Using one fills and saves the look and recompiles the prompts.
     - Characters and places: after the continuity bible and shot plan exist, one Claude call
       over ALL scenes at once proposes the recurring people and places, each as an entry with
       name, kind, description and scenes, with Accept / Discard (and edit before accepting).
       Accepted entries become identities exactly as the manual form creates them (reference
       picked from the generated clips of their scenes). Candidates and the accept/discard
       state live on the VideoJob (not only in the window) so they survive a restart and a
       discarded one is not proposed again. Later, the stronger detector: recurring faces
       found in the generated clips (the already-downloaded, not yet used SFace model - it
       would also tell people apart in a shared frame), offered as "Person A appears in scenes
       3, 9, 12, 16" with a thumbnail; needs the model bundled in the installer.
     Costs one small Claude call per suggestion run for characters; none for the look.
- Negative constraints are stored on every compiled prompt; most are still never sent to
  Muse or Flow. Sent now (2026-10-07): the exact-text rule for graphic scenes, and for a
  live-action scene one plain sentence ("Do not show any text, captions, logos or
  watermarks, and nothing unrelated to this scene."). Not sent: "no identity drift" and "no
  continuity discontinuities" (the generator has nothing to act on there). Whether Muse and
  Flow actually follow the negative sentence is untested.
- The "choose another frame" picker is BUILT (2026-10-07). A regenerated bible keeps manual
  identities but not their on-screen marks in scenes that no longer exist.
- Music defaults to several separately generated pieces stitched with 1 s fades (a piece
  can decay to near-silence before its slot ends - Remedy's first one). One continuous track
  per video is BUILT as an option (Project settings > Background music; untried against the
  live ElevenLabs account); a single mood cannot be regenerated on its own inside it.
- Shot-to-shot colour matching is BUILT (Clips tab, off by default). Corrections that were
  measured before a clip was regenerated are now detected (`color_matching_fingerprint`):
  the Clips tab warns, and the render measures again by itself.
- The 1080p video pass took 1,695 s (28 min) for an 84 s video on this machine; the audio
  re-mix is about 33 s. Not changed: needs a measurement on an idle machine first.
- Pacing: clips are sized to the narration (rounded up to the provider's lengths), so
  there is no pause between scenes - only accidental slack (the trailing silence in each
  voice file, the round-up, Muse's 3 s floor). Genre only changes the pause style inside a
  line. The per-genre hold after each line is BUILT (2026-10-07). Not built: an optional
  0.2-0.3 s voice lead-in after the cut (touches the audio timeline offsets).
- Not code: clip content (a panel leaking into scene 5's clip, scene 15's different-looking
  mother and baby, the woman changing between scenes, AI-written infographic claims) needs
  regenerating those clips. (The 1:24 length against the 2:00 target was dropped as a gap
  on 2026-10-07 - left as it is.)
- A Muse download that times out leaves an unfinished (UI_CHANGED) attempt that counts as
  in-flight and blocks the account; resuming the download of an already-generated video is
  not built, so it costs a regeneration.
- Single-call Content Studio handlers other than the production stages (script intake/lock,
  revision, hooks, narrative architecture, resolving ambiguities) still run on the window thread.
- Project video provider defaults to Google Flow for every new project; a default per
  channel or genre is not built.

## Known limits of the 2026-10-05 reference frame selection

- The score does not check open eyes: in the test a clip's best frame (score 0.94)
  had the character's eyes closed. A usable frame is not guaranteed a good one.
- A scene introducing several NEW PEOPLE still gives them all the same frame (the
  best face in it); telling two people apart in one frame is not built. (A person
  and a place in one scene do get separate frames.)
- A location frame is the sharpest one with no face dominating - it cannot tell a
  place from an object, so a detail-rich close-up can win (a gun's mechanism was
  chosen over a wider shot in the test). Props and vehicles are not identities in
  the bible yet, so they get no reference at all.
- A split scene still takes its reference from the last sub-clip only, not the best
  frame across all of them.
- `REFERENCE_MIN_SCORE` 0.5 and the size/frontal weights come from one test on 60
  clips (about 20 with a person) - confirm on more footage.
- Not built yet from the continuity plan: replacing a weak reference when a later
  scene gives a clearly better frame (the score is stored for it), checking that the
  reference chip is really attached before submit (count the chips; Muse is not
  checked at all today and Flow only checks that some chip is visible), clearing
  stale chips, the per-project continuity level, and the SFace similarity check.
  (Showing the reference used in the Clip check is built.)
- Muse: whether a reference actually changes what Muse draws is unmeasured.

## Known limits of the 2026-10-03 clip check

- It cannot judge whether a clip's picture matches its narration - that is what
  the per-scene still is for; a person still has to glance at them.
- Repeated footage is caught by file bytes and, for Muse, the provider's untrimmed
  source identity. Two separately generated Flow clips that merely look alike are
  different files and are not flagged (no perceptual comparison).
- The length check compares against the real narration length when known, else the
  planned length; it does not check against a trimmed Muse target of a different
  value, and treats a sub-clip scene's crossfade overlap as a flat allowance.
- The verdict is not a gate: Render is not blocked by an ERROR finding.
- Only the first clip of a split scene gets a still.

## Known limits of the 2026-10-02 branding uploads

- The watermark image, CTA clip and title clip are one value per project,
  not per platform: to brand TikTok differently from YouTube, swap the
  file, save, then generate that variant. Already-generated variants keep
  the files they were made with and are not flagged as out of date.
- Uploads only apply to export variants made for a platform; a plain
  (platform "None") export stays unbranded.
- An uploaded title/CTA clip is letterboxed into the frame, never
  cropped, and re-encoded to 30 fps stereo audio so it joins cleanly.

## Reference-image gap (references attach by themselves; prompts are detailed) - scope LOCKED 2026-10-08, NOT BUILT

Found live on Lake Nyos (2026-10-08). The operator's requirement: **"Generate all" must run without
choosing anything per clip.** References attach automatically by default; the operator only changes,
removes or adds more where they want to. Prompts must be detailed enough for a cinematic result.

**Root cause (confirmed in code and project data).** The visual continuity pass
(`VisualContinuityService._build_prompt`) may only mark entities from a fixed "Known recurring
people/locations" list taken from the script-facts extraction. Lake Nyos' list held one place, the
lake. The village (7 scenes whose location text reads "village", "village and surrounding area",
"a rural village near Lake Nyos") was never an identity: no description repeated in its prompts, no
reference extracted after scene 1, nothing attached to scene 2. 16 of 32 scenes named any identity, always
the lake. `IdentitySuggestionService` is meant to catch recurring places but it never ran on that project
(`identity_suggestions` empty; the bible predates it). The compiled prompts are also terse (380-500
characters; "Environment: Same rural village. Lighting: Natural daylight.") and relative ("Same ...")
wording means nothing to a fresh generation. The prompt-quality scorer exists but its scores were never
computed here, so nothing blocked thin prompts.

**What Muse does with a picture (four live attempts, same shot).**
(1) short prompt + picture + the app's "Use the attached reference image for this location..."
sentence: REFUSED ("the prompt plus that image together"); (2) same prompt + picture, no sentence:
generated, a European tile-roof village that ignored the picture; (3) detailed prompt, no picture:
generated, thatched mud huts / red earth / banana trees / misty hills - matches scene 1; (4) detailed
prompt + picture, no sentence: generated, same look as (3). Conclusions: Muse ignores an attached
picture unless the prompt tells it to use it; the sentence sent the picture (people lying on the ground -
scene 1 is about bodies) to the video tool, which refused; a detailed written description alone holds the
look. Characters are different: the Walter clips used "Same character as the attached reference image"
with a clean face and worked. The refusal cause is likely, not proven (a confirming test: the sentence plus a
picture without bodies).

**Locked scope.**
- *Phase 1 - references attach by themselves, and Muse refusals do not stop a run:*
  1. Settings-aware bible: after the per-scene pass, group scenes that share a setting (even unnamed - "the
     village", "the map room") and create a PLACE identity for each automatically (marked on its scenes, a
     visual description - materials, colours, layout, plants, light, not script prose). Added WITHOUT asking;
     the operator can edit or discard afterwards. The existing machinery then applies: reference from the
     first clip made in that setting, attached to later scenes, description repeated.
  2. Fallback for scenes outside any recurring setting: at generation time the best frame of the nearest earlier
     clip in the same setting is used automatically. A one-off scene (a graphic) gets none. The per-scene
     "Add / Change / Remove reference" button (built 2026-10-08) stays as a manual override, never required;
     adding more than one picture to a scene is experimental (two pictures in one prompt is untested on Muse).
  3. Muse rules: for PLACES no "use the attached image" sentence and the written description carries the look;
     CHARACTERS keep the picture and the "same character as the attached reference image" wording. (Flow keeps its
     ingredient attachment; the sentence stays for Flow, untested there.)
  4. Muse refusal handling: recognise the refusal reply ("the tool refused that specific combination..."),
     retry ONCE without the picture, and if refused again mark the scene needs-attention with Muse's own reason.
     First check how the adapter currently sees a refusal (not confirmed) and whether a refused request is charged.
  5. Before coding: run the new place detection on Lake Nyos and Remedy and show the operator what it finds.
- *Phase 2 - detailed, cinematic prompts:* a project style sheet (setting - region, era, culture; architecture
  and materials; climate and vegetation; palette and grade; lighting rules; lens and camera language; background
  sound), drafted from the topic and research in one call and approved once; detailed place and character
  sheets (visual, concrete) repeated in every prompt that needs them; a detailed prompt per scene built from those
  layers plus the scene's own action and camera (a short LLM pass for the scene-specific parts, batched, with a
  checklist: subject, setting specifics, lighting direction and quality, camera/lens/angle/movement, mood, ambient
  sound); a completeness gate before credits are spent (relative or generic fields such as "Same village" /
  "Village." are expanded automatically, what is still thin is flagged on the Prompts tab) reusing
  `CinematicPromptQualityService`. Target about 1,200-2,000 characters per prompt; Flow's limit is unknown and
  must be checked first. In auto mode the sheets are approved automatically and reviewable later.
- *Phase 3 - the Character-mode gap below,* which reuses the same character and place sheets.

**Phase 1 status (2026-10-09):** BUILT - settings-aware bible (places found and added by themselves inside
the visual-continuity step; graphics excluded; a place on the same scenes as one already in the bible is not
added), Muse rules (no "use the attached image" sentence for places), Muse refusal recognition + one retry
without the picture, and the fallback reference (a scene naming no place takes a frame of the nearest earlier clip
in the same setting, by itself; the operator's pick or removal is never replaced). Still open: the Phase 2 items
below; live checks on a real Lake Nyos / Remedy run (this was checked live only up to place detection); a place
whose scenes have no clip yet shows "No reference picture yet" until its first clip exists, then the existing
after-each-scene extraction takes it (first appearance is text-only by design).

**Phase 2 status (2026-10-09):** BUILT - the completeness check on the Prompts tab and the compile-time removal of
"Same ..." / "unspecified" wording; the project style sheet (optional, drafted from the script, blank where the
script is silent); the per-scene detail pass (`SceneDetailService`, stored on `VideoJob.scene_detail_plan`, stale
detail ignored by the compiler); expansion of thin generated place / character descriptions
(`IdentityDetailService`); all run automatically in `run_all` (no click) with a button for older projects.
Still open: a LIVE check of what Claude writes for Lake Nyos / Remedy and the real prompt length and quality;
Flow's prompt length limit (paste test files in `prompt_length_test/`, delete after; Muse takes 3,000
characters); whether very long prompts raise Muse refusals; an enforced stop before generation was deliberately
NOT built (it contradicts "Generate all runs without choices" - thin prompts are fixed automatically and the
remainder is flagged). Estimated LLM cost of the new passes about $0.20-0.30 per 50-scene video on Sonnet.

**Already built toward this (2026-10-08):** the frame picker offers several frames per clip; a picked
reference picture per scene on the Clips tab (with a status line on every scene, a count and a filter); the
Clip check reports a pick a clip was made without.

**Open, to verify while building:** whether the sentence plus a bodies-free picture is accepted; Flow's prompt
length; what an LLM-written "Cameroon, 1986" place sheet gets wrong (facts come from the research text and the
operator approves each sheet); cost - a few calls per project plus about 4 batched scene calls for 32 scenes.

## Character-mode gap: Character-Oriented Video mode - scope LOCKED 2026-10-08, Slice 1 and Slice 2 BUILT 2026-10-09

**Status 2026-10-09:** BUILT (all unit-tested, nothing run on Muse): dialogue model + strict `NAME: line` parser,
script import into one scene per exchange, the project toggle and preset, speakers as recurring people, the
tested dialogue wording (plus the reference-picture sentence at Muse submission), the speech budget (report
only), per-character appearance / outfit / voice drafted automatically from the script and editable, and cast
picture upload (see IMPLEMENTATION_STATE). **Still open:** (1) the 3-scene, one-character Muse pilot - costs
Muse and ElevenLabs credits, so it has NOT been run; the pilot must check that the app's own Muse automation
attaches the reference picture and that the prompt reads right in the Muse page, subtitle timing for dialogue,
and the interaction with Manual/auto content mode. (2) Muse's 10 s length for two-line scenes (needs the pilot:
render trimming / where the clip's own speech is cut). (3) A measured pitch band pre-filling the voice (the pitch
tracker was unreliable). (4) The character sheets are applied automatically, not accepted one by one as the
locked wording said - change if an accept step is wanted. (5) Slice 3 and everything under "Later" below.

**In scope - Slice 1 (no credits needed to build):**
- Project-creation toggle "Character-Oriented Video" (project-level, genre-independent). It
  sets the preset: the clip's own audio is the speech, the ElevenLabs voiceover is muted at
  the final mix (still generated, because its length gives the clip length), the per-genre
  "pause after each line" hold is off, subtitles come from the spoken lines.
- Script import reads `NAME: line`. `Scene` gets a speaker and the spoken line;
  `Scene.narration` is set to the spoken line itself so voice timing, clip sizing and
  subtitles keep working unchanged. Speakers become PERSON identities automatically.
- Prompt wording copied exactly from the tested prompts: `<Name> says clearly in <his/her>
  own voice: "..."`, "lips move naturally in sync with the speech", "Real spoken audio with
  only quiet <room/outdoor> sound, no music", the character's appearance and outfit, the
  reference picture, and on every later scene "same face, same voice, continuing directly from
  the previous scene". A two-person scene: attributed lines in order, "only one person speaks
  at a time; the listener's mouth stays closed", "both faces three-quarter to the camera".
- Speech budget: words per clip against the clip length (about 2.5 words/s at most, plus
  time for action); warn or split the lines when over, and use Muse's 10 s length for
  two-line scenes. Pace numbers are NOT written into the prompt (Muse fits speech to the time
  available - the numbers only contradicted the clip length in the test).

**In scope - Slice 2:**
- Per-character Appearance, Outfit and Voice fields: one LLM call drafts them from the
  script, genre and era; the operator accepts, edits or discards (the same card pattern as the
  suggestions). The Voice line is a precise description in words (age band, pitch word,
  tone, enunciation, volume, accent) repeated verbatim; the measured pitch band of the
  character's first clip can pre-fill the pitch part. Outfit and appearance are repeated in
  every prompt for that character.
- Upload a cast picture for a character (besides choosing a frame from a generated clip).

**Later / only if needed:** Slice 3 - several characters with a reference picture each in one
prompt (the Muse adapter attaches references one after another, but two pictures in one
prompt has never been tested); LLM-written dialogue; Flow as the target provider; a coarse
voice-drift warning; face matching; ElevenLabs speech-to-speech as a fallback if a voice ever
drifts (untried here).

**Checks the pilot must make:** that the app's own Muse automation attaches the reference
picture and fills the prompt correctly (so far the operator attached pictures by hand in the
Muse page); subtitle timing for dialogue (it will come from the voiceover's speech length,
which only approximates Muse's own speech); how the mode interacts with Manual/auto content
mode. Pilot: a 3-scene, one-character video on the operator's Muse account (costs Muse and
ElevenLabs credits; ElevenLabs was at zero on 2026-10-07).

## Open findings from 2026-10-08

- The New Project form's "Primary LLM" and "Fallback LLM" dropdowns are saved on the project
  (`provider_preferences.llm`) but nothing reads them: the content pipeline is built once with
  no profile list, so every call follows the global profile order (priority, then name). Only
  the Reviewer choice is used. Wiring them needs the choice passed through per call or the
  pipeline rebuilt per project. Held by the operator ("do not build it yet").
- The Providers screen's "Default model" suggestions are hardcoded and start with
  `gemini-2.5-flash`, which Google now refuses for new accounts (404 "no longer available";
  the API's own message names `gemini-3.8-flash`). The box is editable, so a model can be
  typed. The list should be refreshed; the other Gemini entries are unverified.
- A transient provider error (a 503 "high demand" or a rate limit) is not retried: the
  request goes straight to the next profile, and with one profile enabled the step fails.
  A short retry with a pause, before failing over, is not built.
- Two real-FFmpeg tests (`tests/test_audio_realignment_real_ffmpeg.py`) time out at their
  hard-coded 120 s FFmpeg limit on the development machine: its CPU stays at 500 MHz of 2,601
  (a Dell Latitude E7250 with no battery installed; temperatures are normal). They fail
  identically on the previous commit and passed in an earlier full run. Environmental, not a
  regression; the same limit probably explains the 28-minute 1080p renders.

- Genre visual mood and story treatment (2026-10-10): only horror, mystery, documentary, history, survival and
  storytelling have a mood; the other genres are unchanged. Existing projects keep their saved style sheet and shot
  plan until those steps are re-run. The style sheet is still one block for the whole video, so a two-era video
  carries both eras in a field that names them (the scene paragraph disambiguates; a palette or camera field that
  names one setting still reaches every scene). The story treatment's opening image cannot be edited before
  accepting, does not regenerate scene 1's shot plan, and its recurring presence can only be a person or a place.
  Not measured: whether the genre direction actually makes a real horror clip look different from a documentary one -
  that needs a real Muse/Flow generation (credits), not yet run.

- Scene visuals (2026-10-10): loading the table from a .txt file is not built ("Write visuals with Claude" was built
  2026-10-14). After applying visuals the shot plan and the written
  scene text still describe the earlier visuals until "Save and rebuild" (or their own buttons) runs; the compiled
  prompts carry them at once. A scene collecting three or more pasted rows is flagged only. Editing directions inside a
  visual (a title card, "hard cut to black", "montage", "match cut") are passed to the generator as written; a single
  AI clip cannot cut, and on-screen text is forbidden by the prompt's avoid rule. Whether Muse or Flow draw the ghosts
  and creatures that a visual asks for (or refuse them) is not yet tested on real clips (credits).

- Transitions (2026-10-10): (1) **A hard cut cannot be forced at one boundary.** The Timeline override list leaves
  out `transition.cut`, and `GenreDirectiveGenerationService._apply_transition_overrides` ignores an override that is
  a cut with no duration (it is indistinguishable from "no override"); and at a boundary a non-cut is preferred over a
  cut (`_select_boundary_instruction`), so both scenes' in/out would need to be cuts. **Not built on purpose:** audio
  timing assumes ONE project-wide transition length - `VoicePipelineStage` places each scene at
  `previous + clip - transition_duration_seconds`, `SoundEffectPipelineStage` uses `(scene - 1) * transition_duration`,
  and `ProductionRenderService._slice_for_scenes` counts crossfades the same way (its own comment: a per-scene override
  that changes a boundary's duration or type "is not accounted for") - so a cut where the genre fades would put every
  later voice, effect and music cue 0.7-0.8 s early per cut. Making it safe needs per-boundary lengths in all of those
  (large, risky) or a "compensated cut" that keeps the genre's overlap length. (2) Per-scene overrides with a different
  transition length have the same audio drift. (3) The shot plan's `transition_in`/`transition_out` text is unused.
  (4) A genre has one preset for all boundaries; nothing picks per scene from content or tension.

- Merge short scenes (2026-10-15): the target (Muse 9 s, Flow 7 s) uses the 2.3 words/second estimate; the real voice
  can run longer, in which case a merged scene needs the existing multi-clip split. Not measured on a real merged
  project end to end (shot plan to generated clip). A merged scene's visual must pick one moment (the visual review
  flags several); no "merge only the very short ones" threshold, and cross-segment merging blends beats (the most tense
  piece wins). After planning again the voiceover must be made again (it is marked stale, not reused - there is no
  per-scene voice reuse for scenes that did not change), and a clip's reference frame taken from a scene that was
  dropped is not removed from the continuity bible. A place reference taken from a scene's own clip is also attached to
  that scene on regeneration (seen on Haunted wife scene 2) - not investigated.

- Visual-only scenes (2026-10-15): limited to 2 to 8 seconds (one clip); a longer silent stretch must be written as several
  markers, and nothing yet joins them. The script-writing prompts the operator gives an outside assistant do not mention
  the marker. A silent scene's description is also its "narration" text everywhere that text is only read (visuals writer,
  visual matching, scene visuals tab), so the visuals writer may write a visual for it instead of leaving it alone. Sound
  effects/music directed per scene still treat it as an ordinary scene (they play under it). Not tried on real Muse/Flow clips.

- Google Flow Omni (2026-10-18): not tried live - one real submission at 4 s or 6 s WITH a reference and one real 10 s clip
  are still needed (they spend Flow credits). A 10 s clip costs more credits than an 8 s one and the app does not show that.
  The Omni model name is fixed in code ("Omni 1.1 Flash"): a renamed model in Flow's picker would fail as "not one of the real
  options". Clips are still not trimmed to their narration on Flow, so a 10 s clip for a 6 s line plays its tail.

- Voice cast (2026-10-18): voice-over only. No per-speaker or per-line delivery (calm, trembling, whispered) yet - a "voice style"
  (per-speaker emotion/pace/energy presets, a per-line tag such as `JOAN (trembling):`, and a Claude proposal step) was agreed as the
  next step and is not built. A speaker is matched by exact name (JUDGE / Judge are one speaker, a typo is a new one) and chooses from
  the built-in voice profiles only. A narration line that starts with an ALL-CAPS word and a colon is read as a speaker. Lines are
  voiced and cached one by one, so a regeneration spends credits on every line of the scene. Subtitles show the spoken text without
  the speaker's name. Not tried with real ElevenLabs voices.
- Style brief (2026-10-18): it only reaches the Claude steps that write visuals; the video generators may still drift from it. It
  does not itself create recurring people (Judge Marsh) or the locked courtroom: those still come from the continuity bible steps
  reading it. Changing it marks nothing stale - the steps must be rebuilt by hand.

- Reference modes (2026-10-19): people and places only (no props such as a gavel or an exhibit card); one picture per identity (no
  front/profile set); regenerating the visual continuity bible resets the GENERATED characters' scenes and pictures (ones added by hand
  are kept); a scene with several pictured characters may attach more references than Flow or Muse accept (unconfirmed); the image
  prompt only helps if the operator's image tool follows it. A gavel-only close-up still gets the full character descriptions in its
  Identity line (asking for hands and robe only was offered, not built).
- Compact prompts (2026-10-19): the paragraph itself, the Identity line and the look sentence can still repeat each other's wording;
  only the labelled duplicate sections were removed.
  Whether the video generators now hold the series style in flashbacks (Joan arc clip 6 drifted before this) is not yet re-tested on a real clip; attaching a style frame from the first clip to every clip was suggested, not built.

- **Compact / Full prompt option (LOCKED for a later build, 2026-10-21, not built):** a per-project "Prompt length" choice on the Prompts tab,
  Full (today's, the default) or Compact. Compact trims the joined prompt by fixed rules, no Claude calls: the look line cut to the palette and
  linework (about 150-200 characters, currently about 440), one short line per character / place VISIBLE in the shot and none when a reference
  picture is attached, the timed beats skipped for clips of 6 s or less, a shorter "no text" line, a total cap of about 1,200 characters
  (Joan arc averages 2,064 with scene detail paragraphs and 2,730 without them; scene 11 stays 3,109 either way - its paragraph is not
  used, cause not found). Applies when prompts are compiled again; existing clips are not changed. Not yet shown to give better clips:
  generate one scene both ways first (about two Muse credits). Until then the operator can shorten the Project look's Colour palette and
  Camera feel fields by hand (saves about 200 characters per prompt).

- Render speed (2026-10-19): measured on a CPU-only 2-core laptop with other work running, so absolute speeds vary. FINAL is still slow
  (the grain). Not done: a cheaper grain that still changes every frame (a pre-made grain loop blended per frame measured +40 CPU-s, not a win),
  rendering the effects at the clips' own 720x1280 before scaling, hardware encoding (this machine has no NVIDIA card; Intel Quick Sync was
  not tried and the filters, not the encoder, dominate), and the vertical-project letterbox: a genre with letterbox bars crops a 9:16 picture
  to a 1080x458 band (Joan arc, genre mystery); whether that is wanted for vertical video is for the operator to decide.

## Explicitly out of scope

- Google Flow, or any browser automation targeting Google Flow's web UI.
  See `AGENTS.md`.

- **Duplicate identities in the continuity bible (2026-10-22):** Salem's bible had "Bridget Bishop" three times (only one with a picture). Lookups by name now prefer the one with a picture, but the extraction that creates the duplicates was not investigated, and the Content tab still lists each duplicate as its own character.

- **No check that the rendered picture matches the audio length (2026-10-23):** a render whose video stream is far shorter than its audio (11 s vs 104 s on Salem) is reported as finished. A post-render probe that fails (or at least warns) when the two differ by more than a few seconds would have caught it at once.

## Stock footage: follow-ups after the source planner and ranking (2026-12-09)

Built since (2026-12-09): the short-clip slowdown/held frame, the download playability check and the footage credits in the description (audio stripping was never needed). Still not built:
- Pick which part of a long stock clip is used (today the start is kept and the rest trimmed).
- The stock search request can carry orientation and a minimum length; the scene search does not send them (ranking does the filtering after the fact).
- Colour/frame-rate consistency across stock and AI clips; per-search caching to protect free-plan search limits.
- Nothing matches on the picture itself, only on the words the provider reports.

## Spoken delivery: follow-ups (2026-12-10)

- No side-by-side audio test of one scene (current, lower stability, emotion tags) before a full voiceover.
- The history voice profile pitches down by 1 step after generation and there is no Voice pitch control in Project settings.
- Tag vocabulary is free text from the AI (lowercase, 1-2 words); no per-genre allowed list yet. Not run against real ElevenLabs v3 yet - try on one project and listen.

- **Genre change does not redo earlier steps (2026-12-12):** see IMPLEMENTATION_STATE.md "Genre changed after import". Scenes, prompts, project look and generated voice made under the old genre are not marked stale; no 're-check genre fit' button exists (the fit check is an LLM call made only at import).
