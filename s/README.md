# Scripts

This `s` directory contains convenience scripts to reduce typing, reduce the risk of errors, and improve consistency when working on the project.

More information on each script can be found in the project's documentation site.

For local dashboard and map testing, run `s/seed-synthetic --dry-run` after `s/up` finishes starting Django. Run `s/seed-synthetic` to create any missing submissions. See [synthetic data](../documentation/docs/developer/useful-scripts.md#synthetic-dashboard-data).

Each script's function should also be documented within its source code. Some scripts use other scripts, so it is recommended to read the source code of any script you intend to use.

## Team changelog

`s/changelog` prints a private Markdown draft from the last seven days of first-parent Git history. It uses `rcpch/live` if available, otherwise `origin/live`. Fetch the upstream branch first and use a full clone. The script reads local history only and never publishes anything.

```bash
git fetch rcpch live
s/changelog
s/changelog LAST_COVERED_SHA rcpch/live
```

Replace `rcpch` with your upstream remote and `LAST_COVERED_SHA` with the last commit included in the previous update. The range excludes that commit. The script prints the new end commit on stderr so you can save the draft separately. Check the deployment and follow the [team changelog instructions](../AGENTS.md#npda-team-changelog) before sharing.
