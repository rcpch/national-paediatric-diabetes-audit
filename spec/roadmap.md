# NPDA roadmap

## Production monitoring

Check existing production monitoring and alert recipients first. Reuse working checks and record how to test them in the NPDA runbook.

- [ ] **R1 - Alert on elevated HTTP 5xx rates.** Use request metrics to set a threshold and minimum request count. Test that the support team receives both the alert and the recovery notice.
- [ ] **R2 - Check availability externally.** Check the public sign-in page from outside the hosting environment without credentials. Test outage and recovery notifications.
- [ ] **R3 - Build a production health dashboard.** Show availability, request volume, response times, HTTP status codes, deployments and background job failures. Show when logs last arrived so a gap in logging is visible even when the error count is zero.
- [ ] **R4 - Track exceptions safely.** Group web and worker errors by type and release. Use synthetic uploads to verify that patient identifiers, clinical data, CSV contents, request bodies and credentials are removed before transmission. Agree access and retention before enabling collection.

## Submission readiness and releases

- [ ] **R6 - Check the next NPDA audit period 90 days before 1 April.** The development seeder skips databases that already have periods. Confirm the production process and owner. Test existing and empty databases across 31 March and 1 April, including overlapping open submission windows, visibility and `get_dataset_year()`. Follow [E12's coverage check](https://github.com/rcpch/rcpch-audit-engine/pull/1528) with a scheduled warning and a named recipient. Keep CI off production data and require approval before opening or closing a period.
- [ ] **R7 - Verify web and worker deployments.** After staging and production releases, compare both images with the intended commit, check traffic, readiness and restarts, and review aggregate error counts. Run a synthetic CSV through the staging worker and confirm completion. Record the checks and rollback procedure in the runbook.
- [ ] **R8 - Repeat critical workflows in Firefox and Chrome.** Use [synthetic fixtures](https://github.com/rcpch/national-paediatric-diabetes-audit/pull/1588) and disposable services. Verify a valid zero survives a visit edit, refresh and subsequent save. Test quick edits under delayed responses, CSV validation and correction, and the distinction between closed periods and read-only roles. Compare saved data with the report for the selected dataset year.
- [ ] **R9 - Agree a submission change window.** Record NPDA's dates and support contacts with the audit team. Prioritise submission blockers, data integrity and urgent security fixes until the team confirms closure. For each fix, reproduce with synthetic data, test related paths and record deployment evidence.
- [~] **R10 - Maintain a team changelog.** Generate a draft from merged changes, verify deployments and summarise user-visible changes in one internal forum topic. Record the last covered commit after each approved update. Follow the [E12 example](https://forum.rcpch.tech/t/796).
- [ ] **R11 - Check automation after merge.** Follow [#1581](https://github.com/rcpch/national-paediatric-diabetes-audit/pull/1581) through the first run on `live`. Check both PR and deployment workflows, including action version comments against the exact pinned releases. Record how to run the same checks locally.

## After submission

- [ ] **R5 - Review [#1291](https://github.com/rcpch/national-paediatric-diabetes-audit/issues/1291) once the audit team confirms submission has closed.** Assess Django 6 and a PostgreSQL-backed worker for CSV uploads. Test large synthetic uploads, retries and recovery after a worker restart before deciding whether to retire Celery and Redis.
