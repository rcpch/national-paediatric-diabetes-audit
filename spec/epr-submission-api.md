# Direct submission from an electronic patient record

**Status: synthetic prototype only.** No pilot unit or supplier has committed to this interface in the evidence reviewed. Keep it in draft until a unit and supplier can demonstrate a workflow together. The deployed NPDA accepts CSV uploads and questionnaire entry.

## Who would use it?

The customer is a paediatric diabetes unit (PDU). Today, staff using [Twinkle](../documentation/docs/developer/submission.md) export an audit file, upload it, review errors, correct the clinical record and export again. The aim is to remove manual file handling while keeping corrections in the source system. A successful pilot should reduce staff time without creating a second record to maintain.

The software client would be the supplier's integration or a trust's extraction service. [Issue #923](https://github.com/rcpch/national-paediatric-diabetes-audit/issues/923) names Twinkle and records discussions with Epic, Oracle Health, PRSB and HQIP. Those discussions raised FHIR bundles. [PR #1011](https://github.com/rcpch/national-paediatric-diabetes-audit/pull/1011) instead tried individual JSON patient and visit operations. These are different proposals.

## What to ask a pilot partner

1. Name the PDU and supplier engineers who can send a synthetic submission and process a validation response. Measure the staff time spent on the equivalent CSV submission and correction.
2. Ask for a sample export. Compare sending the existing CSV automatically, sending a FHIR bundle and updating individual records. Establish whether the sender needs to read patient records at all.
3. Demonstrate a correction, a retry after a timeout, a transfer and a resubmission when two audit periods are open. Agree which system owns each change, how to avoid duplicate visits, when a submission is complete and how the unit can revert to CSV.
4. Agree clinical code mappings, validation parity, supplier identity, revocation, audit history and information governance before any live trial. Use opaque references in a deployed design and keep identifiers out of URLs, logs and notifications.

## What this branch tests

`s/test-api` uses a separate Django settings module and test database. The application settings, URL configuration and production dependencies stay unchanged. Only the test harness loads the OAuth profile, migration and API routes. [Run the tests](../s/README.md#supplier-api-prototype) with synthetic data.

The harness binds a test token to one active user and PDU, selects an explicit open audit period and requires one active submission. Patient and visit writes use the corresponding dataset's fields and forms. The tests use NHS numbers or Jersey references generated for testing. They exercise single-record operations and reject deletes, ambiguous submissions and writes to CSV submissions.

This is a way to compare behaviour with the existing forms. It does not implement a supplier onboarding flow, automated token renewal, bulk import, retry handling, submission sign-off or FHIR. The test token is created directly by fixtures. The test routes still contain synthetic identifiers and must never be exposed to real records.
