# Coverage map

The pre-cleanup suite had 134 test methods: 54 Lite tests and 80
older full-graph/fixed-pipeline tests. Cleanup retained the behavior
that still belongs to Ceres Lite, ported behavior whose mechanism
changed, replaced behavior whose semantics intentionally changed,
and retired behavior owned by removed machinery or by the generic
workflow system.

Current retained suite:

```bash
python3 -m unittest poc.tests.test_ceres_lite
```

71 tests cover schema/intake, external identity and atomicity,
clustering and ordinary opposing claims, exact identifier retrieval,
dispatch/outcomes, batch receipts and recovery, contract/adapter
malformed input, acceptance fixtures, structured producers, the P0
guarantees (`submit_decisions` as the only model-facing write, a
rejected two-observation operation leaving no partial change and
completing exactly once on retry, expired/out-of-scope clusters
being unable to dispatch, and one open workflow per cluster across
retries), and active-only final expiry.

## Disposition summary

| Disposition | Count | Meaning |
|---|---:|---|
| Retained | 21 | Same behavior, same essential test |
| Ported | 62 | Behavior retained through `LiteStore`, scripted `AgenticConsolidator`, or direct consolidator tools |
| Replaced | 5 | Old semantics intentionally superseded; new test asserts the replacement |
| Retired | 46 | Removed machinery or workflow-system responsibility; no Lite behavior to preserve |
| **Total** | **134** |  |

## Added or strengthened coverage

Cleanup added explicit tests for:

- exact independent traces remaining active and reinforcing;
- schema containing no entities, edges view, or candidate work table;
- legacy line input rejected without mutation;
- malformed JSON and malformed native-tool arguments without mutation;
- opposing claims in separate ordinary clusters in both arrival
  orders, repeats reinforcing only their own claim, and no stored
  relationship/tool/payload expansion;
- late Billing evidence found by complete paginated exact identifier
  lookup before clustering, with investigator refresh/pause during
  open and `not_yet` workflows;
- legacy competition rows left untouched and unread;
- external-key interruption rollback/retry and legacy orphan repair;
- completed-epoch callback replay idempotence;
- post-`done` recurrence requiring two new traces;
- model outage preserving work and recovering next pass;
- structured linked producers as the replacement for flag sync;
- dated lifecycle examples A/B/C and boundary-without-sweep checks;
- expired exact match filtered before ranking, limit, totals,
  pagination, direct reads, prior outcomes, counts, and resumed
  context;
- reserved/open/`not_yet` ownership past TTL and terminal
  suppression/recurrence;
- external source-confirmation refresh, silence, late delivery,
  simultaneous import, reuse after expiry, and migrated-database
  lifetime-unique removal;
- pending-observation backlog rule and receipt replay after expiry,
  including the entire response/summary and an active control ref;
- recurrence from source-confirmation time strictly after closure
  (earlier/equal/later for `no_action` and `done`, external rescans
  excluded);
- index catalog, routine query plans, ordering/totals with many
  retired rows, unswept expiry, and migrated-store removal of the
  redundant dispatch index.

## Explicit behavior losses

Retired coverage is not hidden. The current checkout no longer
provides:

- entity registry, aliases, generations, lifecycle, or fuzzy entity
  linking;
- typed graph edges or edge-derived views;
- claim splitting or splitter grounding validation;
- fixed splitter/triage/miner/judge pipeline stages;
- judge verdict caching or dirty-hash pipeline economics;
- keyword mining or automatic candidate-work derivation;
- work claim leases, preconditions, dependency transitions, or
  candidate-work deduplication lanes;
- structured flag synchronization as a built-in subsystem;
- single-decision comparison mode;
- legacy line protocol decoding.

Some losses are intentional ownership changes: investigation claim
leases, dependencies, certification, and execution belong to the
generic workflow system. Others are design removals: entities,
edges, splitting, and mining were not load-bearing for arbitrary
observations plus agentic consolidation.

## Test-by-test accounting


### Retained (21)

- `test_observation_id_immutable` (LiteTest)
- `test_writer_gets_no_feedback_about_others` (LocationAndBoundsTest)
- `test_agentic_small_fixture_zero_semantic_search` (AgenticConsolidatorTest)
- `test_agentic_large_fixture_dispatch_defer` (AgenticConsolidatorTest)
- `test_batch_refs_receipts_duplicate_and_dependents` (BatchRecoveryTest)
- `test_agent_path_cap_restart_decisions_once_idle_free` (BatchRecoveryTest)
- `test_malformed_and_budget_resume_pending_decision` (BatchRecoveryTest)
- `test_reserved_dispatch_reconciles_on_restart_runner` (BatchRecoveryTest)
- `test_compact_summaries_pagination_complete_flag` (BatchRecoveryTest)
- `test_composite_unique_both_optional` (CompositeExternalLinkTests)
- `test_list_namespace_and_chain` (CompositeExternalLinkTests)
- `test_completeness_truthful_in_final_prompt` (ReferenceImplementationContractTest)
- `test_retry_instruction_delivered_and_no_replay` (ReferenceImplementationContractTest)
- `test_context_complete_records_omission_and_reread_after_eviction` (ReferenceImplementationContractTest)
- `test_structured_decisions_opposing_and_unresolved` (renamed; ordinary create) (ReferenceImplementationContractTest)
- `test_canonical_playbook_has_no_local_output_hacks` (ReferenceImplementationContractTest)
- `test_native_tool_call_beats_accompanying_prose` (ReferenceImplementationContractTest)
- `test_word_cap_rejects` (TestIntake)
- `test_identifier_exact_first_paraphrase_surfaces` (TestHybridSearch)
- `test_embedding_model_mixing_refused` (TestLongitudinal20261228)
- `test_observation_id_reuse_idempotent_or_rejected` (TestExternalTrial20261229)

### Ported (62)

- `test_no_edges_table_only_derived_view` (LiteTest)
- `test_atomic_observation_and_work_identity` (LiteTest)
- `test_trap_not_deprecated_no_work` (LiteTest)
- `test_reader_blocks_then_migration_unblocks` (LiteTest)
- `test_material_keep_blocks_removal_not_migration` (LiteTest)
- `test_stale_suppression_and_generation_reintroduction` (LiteTest)
- `test_lookalikes_do_not_merge` (LiteTest)
- `test_idempotent_repeat_zero_calls` (LiteTest)
- `test_model_outage_degrades_loudly_without_promotion` (LiteTest)
- `test_sync_flags_golden_path` (LiteTest)
- `test_dispatch_reject_suppresses_recreation_until_new_evidence` (TestExternalWorkflow)
- `test_not_yet_then_completed_done_tombstones` (TestExternalWorkflow)
- `test_contradiction_after_dispatch_requests_recall` (TestExternalWorkflow)
- `test_low_confidence_duplicate_not_merged` (TestArbitraryFirst)
- `test_arbitrary_observation_gets_proposal_call` (TestArbitraryFirst)
- `test_redundancy_is_reinforcement` (TestStigmergy)
- `test_later_migration_supersedes_reader_not_contradiction` (TestTemporalGuard)
- `test_one_open_workflow_per_cluster_idempotent` (TestClusterDispatch)
- `test_cluster_row_reinforcement_ttl_and_dispatch_state` (TestFormalCluster)
- `test_drop_cooldown_and_cluster_expiry` (TestDecayBackoff)
- `test_not_yet_never_decays` (TestDecayBackoff)
- `test_rich_read_api_and_soft_delete` (TestQueryAPI)
- `test_dummy_workflow_end_to_end` (TestDummyWorkflow)
- `test_location_optional_and_directory_auto_derived` (LocationAndBoundsTest)
- `test_bounded_pass_defers_and_resumes_without_reprocessing` (LocationAndBoundsTest)
- `test_deferred_observations_preserved_across_passes` (AgenticConsolidatorTest)
- `test_cluster_owns_dispatch_retries_and_second_epoch` (AgenticConsolidatorTest)
- `test_idempotent_insert_returns_existing` (LinkedIdTests)
- `test_query_api_and_cluster_of_one` (LinkedIdTests)
- `test_unlinked_never_collide_and_can_reinforce` (LinkedIdTests)
- `test_unique_enforced_in_storage` (LinkedIdTests)
- `test_chain_observation_cluster_workflow` (ExternalLinkChainTests)
- `test_sync_states_and_idempotence` (TestStructuredSync)
- `test_sweep_idempotent` (TestSweep)
- `test_contradiction_resolution_and_as_of` (TestTemporal)
- `test_exact_key_collision_merges_into_structured` (TestWorkDedup)
- `test_fuzzy_merge_and_overlapping_distinct_kept` (TestWorkDedup)
- `test_abandon_on_permanent_blocked_by_live_contradiction` (TestPermanentPolicy)
- `test_unlinked_observation_intake_and_hint` (TestObservationDedup)
- `test_parse_failure_is_unrelated_and_counted` (TestJudgeFailurePaths)
- `test_rollout_completes_between_syncs` (TestSyncStateChanges)
- `test_resolve_textual_dispute_without_edge` (TestResolutionPaths)
- `test_winner_work_unblocked_loser_work_abandoned` (TestResolutionPaths)
- `test_word_cap_entity_and_work` (TestSearchAndCaps)
- `test_not_deprecated_derives_no_removal_work` (TestSimFindings20261225)
- `test_abandon_deferred_by_textual_removal_claim` (TestSimFindings20261225)
- `test_sync_permanent_abandons_existing_work` (TestLongitudinal20261228)
- `test_stale_suppressed_reintroduction_fresh_work` (TestLongitudinal20261228)
- `test_unlinked_observation_linked_by_identifier` (TestLongitudinal20261228)
- `test_dirty_tracking_zero_calls_when_unchanged` (TestLongitudinal20261228)
- `test_temporal_supersession_not_contradiction` (TestLongitudinal20261228)
- `test_normative_claim_never_duplicate_merged_into_factual` (TestGlimmerG4Findings20261229)
- `test_reader_claim_naming_field_links_and_blocks` (TestGlimmerG4Findings20261229)
- `test_startup_outage_degrades_and_preserves_pending` (TestModelOutageG6)
- `test_mid_sweep_death_no_cache_poisoning_then_recovery` (TestModelOutageG6)
- `test_work_dedup_judge_outage_defers_creation` (TestModelOutageG6)
- `test_distinct_classes_templated_descriptions_never_merge` (TestExternalTrial20261229)
- `test_reintroduced_class_work_not_absorbed_by_old_epoch` (TestExternalTrial20261229)
- `test_nonmaterial_contradiction_does_not_block_shared_remedy` (TestExternalTrial20261229)
- `test_material_contradiction_still_blocks_work` (TestExternalTrial20261229)
- `test_differently_qualified_entities_do_not_merge` (TestExternalTrial20261229)
- `test_removal_contradiction_does_not_block_migration` (TestExternalTrial20261229)

### Replaced (5)

- `test_batch_line_protocol_parser` (LiteTest)
- `test_exact_write_dedup_no_prewrite_search` (TestExternalWorkflow)
- `test_malformed_batch_rejected_before_mutation_restart_replay` (ReferenceImplementationContractTest)
- `test_sweep_merges_duplicate_observations` (TestObservationDedup)
- `test_exact_duplicate_costs_no_judge_call` (TestModelOutageG6)

### Retired (46)

- `test_rename_merges_to_current_identity` (LiteTest)
- `test_claim_lease_and_double_claim` (LiteTest)
- `test_observe_about_and_query` (TestIntake)
- `test_derivation_blocked_then_ready` (TestSweep)
- `test_triage_and_mine_proposes_blocked_work` (TestMiner)
- `test_claim_complete_abandon` (TestLifecycle)
- `test_exact_key_resolves_entity_alias` (TestWorkDedup)
- `test_sweep_lane_canonical_selection_and_resurface` (TestWorkDedup)
- `test_sweep_entity_duplicate_merge_and_alias_resolution` (TestEntityDedup)
- `test_structured_entities_never_merge` (TestEntityDedup)
- `test_not_before_and_depends_on_flip_ready` (TestPreconditionTransitions)
- `test_verdict_cache_avoids_second_judge_call` (TestJudgeFailurePaths)
- `test_search_excludes_duplicate_work` (TestSearchAndCaps)
- `test_descriptive_edge_write_read_search_snapshot` (TestEdgeVocabulary)
- `test_core_edge_endpoint_validation` (TestEdgeVocabulary)
- `test_descriptive_edge_has_no_behavioral_effect` (TestEdgeVocabulary)
- `test_legacy_edge_type_migration` (TestEdgeVocabulary)
- `test_glimmer_triage_empty_answer_defaults_to_mine` (TestSimFindings20261225)
- `test_claim_guards_and_lease_expiry` (TestLongitudinal20261228)
- `test_trap_field_not_mined` (TestLongitudinal20261228)
- `test_alias_union_view` (TestLongitudinal20261228)
- `test_judge_parse_failure_not_cached` (TestLongitudinal20261228)
- `test_bundle_split_children_inherit` (TestClaimSplitting20261229)
- `test_atomic_not_split_and_sweep_idempotent` (TestClaimSplitting20261229)
- `test_twin_bundles_partial_merge` (TestClaimSplitting20261229)
- `test_cross_entity_claims_never_merge` (TestClaimSplitting20261229)
- `test_family_resolution_preserves_factual_sibling` (TestClaimSplitting20261229)
- `test_splitter_hallucination_rejected_bounded` (TestClaimSplitting20261229)
- `test_validate_claims_grounding` (TestClaimSplitting20261229)
- `test_fuzzy_link_and_decoy` (TestFuzzyLinking20261229)
- `test_siblings_never_judged_against_each_other` (TestGlimmerG4Findings20261229)
- `test_historical_search_returns_split_parent` (TestGlimmerG4Findings20261229)
- `test_splitter_outage_leaves_split_state_null` (TestModelOutageG6)
- `test_obviously_atomic_skips_splitter_bundle_does_not` (TestModelOutageG6)
- `test_triage_outage_defers_and_retries` (TestModelOutageG6)
- `test_miner_outage_does_not_save_dirty_hash` (TestModelOutageG6)
- `test_miner_output_failure_bounded_and_loud` (TestModelOutageG6)
- `test_rename_canonical_is_current_identity` (TestExternalTrial20261229)
- `test_alias_lifecycle_state_resolves_canonical` (TestExternalTrial20261229)
- `test_miner_dirty_hash_ignores_work_status_flips` (TestExternalTrial20261229)
- `test_signal_first_triage_skips_model` (TestExternalTrial20261229)
- `test_splitter_pronoun_fragment_rejected` (TestExternalTrial20261229)
- `test_judge_cache_key_includes_prompt_version` (TestExternalTrial20261229)
- `test_miner_contradiction_reason_not_keyword_condition` (TestExternalTrial20261229)
- `test_explicit_current_rename_beats_observation_volume` (TestExternalTrial20261229)
- `test_qualified_unqualified_entity_alias_merges` (TestExternalTrial20261229)

