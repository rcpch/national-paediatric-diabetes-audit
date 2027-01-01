# Replacing a questionnaire with a CSV

The unit's active submission stays in use until the CSV worker accepts the replacement. This applies to one unit and audit period at a time. A switch changes how the unit submits data. It does not remove any patients.

## What the first CSV must include

The export contains one row per visit. A patient with no visits gets one row with their patient and leaving details and all visit fields blank. NPDA imports that row without creating a visit. A row with any visit data still goes through visit validation, even if the date is missing or invalid.

Every patient's transfer must belong to the submitting unit. If a transfer is missing or belongs to a different unit, NPDA stops the export or switch so staff can resolve the discrepancy. For older submissions that record only the audit start year, the selected audit period must match that year.

The first CSV after switching must include every questionnaire patient, each of their visits by date (including repeated dates), and any recorded dates and reasons for leaving. NPDA compares the saved records using NHS numbers, or unique reference numbers in Jersey. Additional patients and visits are allowed. The check does not compare every clinical measurement. The unit must review any changes to those values.

For example, if two patients are copied from the previous year and only one has a visit, the export includes both patients. A file containing just the visit will fail. The unit can download the questionnaire, reconcile the file and try again. Staff should never invent a visit to get a file accepted.

## Recovery

On switching, NPDA saves the questionnaire in the submission's existing CSV field. It refreshes this copy immediately before replacing the records. The copy contains the fields in the audit period's CSV template. Calculated fields and internal database identifiers are outside that template.

Users with CSV download permission can find **Download questionnaire CSV** in submission history after replacement. In the national submissions list, select **Show previous questionnaire exports**. Keep downloads secure and delete local copies after use. Reconcile with any later submissions before uploading corrections. Uploading an older file on its own can remove subsequent work.

NPDA checks the patient and visit totals for every file, including an initial upload. It activates a replacement and removes the previous records in one database transaction. If a newer file arrives or the active submission changes during processing, NPDA refuses the stale upload. Each progress page follows its own file. A timeout means the result is still unknown. Check submission history before submitting another file.

## Release checks

Pause new uploads and switches, then drain outstanding uploads before applying migration `0052` and updating both Django and the CSV worker. The new Celery task `project.npda.tasks.upload_staged_csv` has a distinct name so the old worker cannot apply its deletion logic to a new upload. A mismatched worker can discard the task. Verify both running versions and the registered task before resuming uploads. Test with synthetic records in staging, including a rejected first file followed by a successful retry.

If a worker stops abruptly, a file may remain queued or processing. Check the worker and the active submission. Once the worker is healthy, a fresh upload can supersede the interrupted one. Do not mark a partially processed submission active by hand.

Earlier completed switches cannot be reconstructed from the old placeholder. For any suspected omission, check the available database restore window and reconcile retained files with the unit's source records through approved channels. Never restore over the live database.

See [#1597](https://github.com/rcpch/national-paediatric-diabetes-audit/issues/1597) and the [route and worker tests](../project/npda/tests/view_tests/test_questionnaire_replacement.py).
