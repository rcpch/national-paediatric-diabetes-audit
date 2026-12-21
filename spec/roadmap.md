# NPDA roadmap

## Production monitoring

Check existing production monitoring and alert recipients first. Reuse working checks and record how to test them in the NPDA runbook.

- [ ] **R1 - Alert on elevated HTTP 5xx rates.** Use request metrics to set a threshold and minimum request count. Test that the support team receives both the alert and the recovery notice.
- [ ] **R2 - Check availability externally.** Check the public sign-in page from outside the hosting environment without credentials. Test outage and recovery notifications.
- [ ] **R3 - Build a production health dashboard.** Show availability, request volume, response times, HTTP status codes, deployments and background job failures. Show when logs last arrived so a gap in logging is visible even when the error count is zero.
- [ ] **R4 - Track exceptions safely.** Group web and worker errors by type and release. Use synthetic uploads to verify that patient identifiers, clinical data, CSV contents, request bodies and credentials are removed before transmission. Agree access and retention before enabling collection.

## After submission

- [ ] **R5 - Review [#1291](https://github.com/rcpch/national-paediatric-diabetes-audit/issues/1291) once the audit team confirms submission has closed.** Assess Django 6 and a PostgreSQL-backed worker for CSV uploads. Test large synthetic uploads, retries and recovery after a worker restart before deciding whether to retire Celery and Redis.
