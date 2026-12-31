# Production monitoring

Azure Monitor checks the live NPDA web application every minute. It alerts the Incubator team when the application returns **three or more HTTP 5xx responses in the preceding five minutes**. Azure counts responses across all replicas and revisions. Repeated failures from a single user can trigger the alert.

The rule uses the Azure Container Apps `Requests` metric, summed with `statusCodeCategory` set to `5xx`. It runs independently of Django and the CSV worker. It measures an error count, so the same threshold applies during quiet periods and submission peaks.

## Investigating an alert

Compare the 5xx count with total request volume, check when Azure last received metrics and compare the incident time with deployments and replica restarts. Check the affected workflow separately. Azure can resolve an alert automatically even if users still have problems.

Requests that never reach the application, stalled CSV jobs and missing telemetry need separate checks. The rule covers the live audit application only. Staging and PREM are outside its scope.

RCPCH staff can find the response procedure, routing and notification tests in the [NPDA Audit Platform Runbook](https://forum.rcpch.tech/t/257) under **Monitoring**. Keep raw request data, patient details and credentials out of incident reports. Use a disposable application and synthetic traffic for alert tests.
