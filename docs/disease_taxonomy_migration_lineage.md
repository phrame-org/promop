# Disease taxonomy migration lineage and test environments (#3100)

Read-only findings for #3100, 2026-12-07. Base: `cb-v2`.

> **2026-12-21 update:** the leaves have moved since this snapshot: cb-v2
> (`origin/cb-v2` @ `e64b84374`) is at `0419_race_other_detail_3327` and
> `origin/dev` @ `2980b0f16` is at `0405_wearable_workout`. They still diverge
> at `0382` (`0382_merge_cb_v2_and_dev_20261129` vs
> `0382_open_wearables_unrecognized_types`), and there is still no merge
> migration joining the two histories. The 0390/0393 leaves below are the
> historical 2026-12-07 evidence.

## The cb-v2 / dev fork

Both branches descend from `0381_rankers_disagree`, but their migration
histories diverge at `0382`:

| | cb-v2 | dev |
|---|---|---|
| `0382` | `0382_merge_cb_v2_and_dev_20261129` | `0382_open_wearables_unrecognized_types` |
| `0383`–`0388` | cb-v2 disease/provisional migrations | dev phone-sync / PHR / generator migrations |
| `0389` | `0389_breast_tumor_laterality_location` | `0389_field_mapping_read_only` |
| `0390` | `0390_seed_breast_tumor_attributes` | `0390_wearable_loinc_metric_fields` |
| `0391`–`0393` | — | `0391_field_mapping_additional_concepts`, `0392_wearable_body_sleep_workout_fields`, `0393_mint_oura_activity_time_concept` |

cb-v2 has one `omop_core` leaf, `0390_seed_breast_tumor_attributes`. dev ends
at `0393_mint_oura_activity_time_concept`. There is no merge migration
joining the two histories. Repeated numeric prefixes alone are legal; the
conflict appears when the file sets are integrated.

**A merge migration on today's cb-v2 is wrong.** It would have to depend on
a dev migration that cb-v2 does not contain, so graph loading fails. A merge
migration can land only:

- in a cb-v2-targeted synchronization PR **after** both histories and their
  matching model changes are present; or
- on the combined integration branch, owned by the promotion owner.

Applied migration names are immutable. Do not renumber `0389`/`0390`.

## Ownership

`CODEOWNERS` names `@adamblum` as the default reviewer, but the cb-v2 ↔ dev
graph join is owned by **@LeoMo42**, confirmed 2026-12-07. The owner prepares
the merge-migration dry run, links the synchronization PR, and runs migrations
from:

1. an empty database;
2. the pinned cb-v2 leaf (`0390_seed_breast_tumor_attributes`);
3. the pinned dev leaf (`0393_mint_oura_activity_time_concept`).

`#2968` Phase 2 must not add a numbered migration until that owner's
synchronization PR and merge migration land.

## Environment matrix

| Need | Environment | Status |
|---|---|---|
| Schema + seed baseline | CI `fresh_migrate` disposable `promop_fresh` | **Authoritative.** Rebuilt from the PR SHA; now runs `manage.py check_taxonomy_seed`. |
| Local schema + seed | `promop_taxonomy_fresh` on port 5433 | Verified 2026-12-07: `Disease=9`, `Category=7`, `seed_pairs=98` (BC 30, CLL 21, FL 13, MCL 8, MM 26); `makemigrations --check` clean. Re-run on 2026-12-21 with #3069: `seed_pairs=99` (BC 31). |
| Installation distribution | `ctomop_dev` (`PROMOP_DB_URL`) | Read-only, dev lineage, pre-#2969 (`0389`/`0390` are the dev migrations; no breast columns). Use only for the Phase 1 distribution; never for a cb-v2 upgrade test. |
| Behavior / Episode ownership | pytest fixtures, especially `tests/test_lines_per_cancer.py` | Covers two cancers on one patient, two line 1s, a parented and an unparented line, a primary switch and a removed diagnosis. |
| Patient-level cb-v2 upgrade | none available | Needs a staging copy or a cb-v2 patient database; owner/access not yet named. |

## Disease Episode fixture

The Phase 3 prerequisite is not a new database. `tests/test_lines_per_cancer.py`
already creates:

- a `32528` Disease Episode per cancer;
- two `32531` treatment-regimen lines with `episode_parent_id` pointing at
  the matching Disease Episode;
- an unparented historical line that follows the primary cancer on read;
- a primary switch and a removed-diagnosis case.

The remaining gap is **alias equivalence**: a stored `disease:MM` and a
derived `disease:multiple-myeloma` are different exact strings.
`find_disease_episode` matches the stored key exactly, so Phase 3 must add a
slug-alias lookup and a test that both spellings resolve to the same Episode.
That test belongs to Phase 3, not to this environment ticket; this ticket
records the fixture and the gap.

## First fix already landed

`feat(taxonomy): add fresh-install seed check and code allocation (#2968)`
(`c88c8661`) adds:

- `omop_core/management/commands/check_taxonomy_seed.py`;
- the `fresh_migrate` CI step;
- `tests/test_check_taxonomy_seed.py` (4 tests in that commit; 7 on this branch).

It does not change the migration graph and does not depend on dev.
