Easy reference for useful scripts to make development a breeze.

## Synthetic dashboard data

Start `s/up` and wait for Django to finish creating the local accounts, audit periods and units. In another terminal at the repository root:

```bash
s/seed-synthetic --dry-run
s/seed-synthetic
```

Sign in with the local admin account and open the PZ999 dashboard. Compare the two most recent visible audit periods and check the national submissions map. The seeder uses the existing unit coordinates and generates patient locations, deprivation quintiles and clinical observations locally. The map still needs working development API credentials to display tiles.

An empty development database with all three units gets 56 patients at PZ999, 28 at PZ251 and 16 at PZ252 per period. Each patient has five visits. This reproduces the shape of the demo with fresh random values. The locations and quintiles are illustrative and do not represent actual postcode lookups.

The command skips any unit and period that already has a submission, including an inactive one. It also skips missing units and units without coordinates. It requires `DEBUG=True`, the local Compose database host `postgis` and the configured local admin. It refuses to run in Azure Container Apps.


## Create and run the development environment:

```console
`s/up`
```

## Create and run the development environment **with the VSCode debugger available for the Django server**:

```console
s/up-debug
```

This sets up the save development environment as `s/up` but additionally uses some overrides to enable Debugpy.

Once running, add a breakpoint in your code (little red dot in the margin next to line numbers), and use the hotkey `F5` to start the debugger. The debugger will pause at the breakpoint and you can inspect variables and step through the code.

Unforunately, this doesn't work with running `manage.py` commands, nor `pytest` yet, but runs for the Django Server. For debugging those environments, use the `pdb` debugger through `breakpoint()`s.


## Auto-rebuild Tailwind CSS when adding new classes:

```console
s/watch-tailwind
```

!!! info " **Why?**"
    Tailwind tree-shakes unused CSS classes on build. Therefore, you must rebuild the `styles.css` file when adding new Tailwind classes not previously used.

    This script watches for changes and rebuilds the CSS file automatically.


## Fill in or recalculate fields from external APIs for an audit period:

Some patient and visit fields are calculated from external APIs when a record is saved. If an API was unavailable at the time those fields are left empty. The `recalculate_external_fields` management command fills them in for one audit period:

| Model | Fields | Source |
| --- | --- | --- |
| Patient | `location_bng`, `location_wgs84` | postcodes.io |
| Patient | `index_of_multiple_deprivation_quintile` | RCPCH Census Platform |
| Patient | `gp_practice_ods_code` / `gp_practice_postcode` (whichever is missing, from the other) | NHS ODS |
| Visit | `height_centile`, `height_sds`, `weight_centile`, `weight_sds`, `bmi_centile`, `bmi_sds` | RCPCH Digital Growth Charts |
| Visit | `bmi` | calculated locally from height and weight |

```console
s/recalculate-external-fields 2026-2027                # missing values only
s/recalculate-external-fields 2026-2027 --rebuild      # recalculate everything
s/recalculate-external-fields 2026-2027 --dry-run      # count lookups, no API calls
s/recalculate-external-fields 2026-2027 --pz-code PZ130  # one PDU (options after the slug are passed through)
```

### Common usage patterns

```console
# Fill in missing values (the default)
python manage.py recalculate_external_fields --audit-period 2026-2027

# Recalculate every field for every patient and visit
python manage.py recalculate_external_fields --audit-period 2026-2027 --rebuild

# Restrict to one PDU
python manage.py recalculate_external_fields --audit-period 2026-2027 --pz-code PZ130

# Count the lookups that would be made, without calling any APIs or saving
python manage.py recalculate_external_fields --audit-period 2026-2027 --dry-run

# Print a line per patient and visit
python manage.py recalculate_external_fields --audit-period 2026-2027 -v 2
```

Superusers can also run it from the Django admin: **Administrative tools → Recalculate external fields**. Pick an audit period and whether to fill in missing values or rebuild, preview the counts, then confirm. The admin page runs the command within the web request, so a large audit period can time out; if it does, rerun it with "Only fill in missing values" until nothing is left.

### Notes

- `--audit-period` is required. Patients in that audit period's active submissions, and their visits, are processed.
- By default only missing values are looked up and written (a populated field is never overwritten, even when another field in its group is missing), so the command can be rerun until nothing is left. A BMI missing on its own is calculated locally without calling the Growth Charts API. `--rebuild` looks up every field again, for example after a change to the IMD dataset.
- Each field group (location, IMD quintile, GP practice, height, weight, BMI) is handled on its own:
    - A failed lookup, or a null centile or SDS from the Growth Charts API, never clears an existing value, including during a rebuild. A partial result (e.g. a centile without its SDS) saves what it has and is counted as failed.
    - If one API raises an unexpected error (for example a Census Platform timeout), the other groups are still filled in.
    - A value is only written if the record still has the inputs the lookup used (postcode; GP ODS code and postcode; date of birth, sex, measurement date, height and weight) and, when filling in missing values, the value is still missing. A record edited while the lookup ran is left alone and counted as "changed".
- Records without the data needed for a lookup are skipped: no postcode or an unknown/reciprocal postcode (location and IMD), Jersey and Isle of Man postcodes (IMD), no GP ODS code or postcode (GP practice), and no date of birth, measurement date, or known sex (centiles).
- Values are saved with a queryset `.update()`, so nothing else on the record changes.
- The England IMD year comes from `AuditPeriod.get_england_imd_year()`:
    - dataset year 2026+ -> England IMD year 2025
    - dataset year 2021 -> England IMD year 2019
- Country is resolved from postcode lookup and sent to the IMD endpoint.
