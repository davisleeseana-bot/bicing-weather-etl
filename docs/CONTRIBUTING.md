# Contributing & Versioning Rules

These are the team rules for working on the **Bicing Availability & Weather ETL Pipeline**.
Everyone follows them so that the code, the containers and the data stay traceable.

## 1. Branches

- `main` always contains working code. Nobody commits directly to `main`.
- Every task gets its own branch, created from an up-to-date `main`:

  ```bash
  git checkout main
  git pull
  git checkout -b feature/extract-weather
  ```

- Branch names: `<type>/<short-description>`

  | Type | Use for | Example |
  |---|---|---|
  | `feature/` | new functionality | `feature/extract-bicing` |
  | `fix/` | bug fixes | `fix/weather-timeout` |
  | `docs/` | documentation only | `docs/report-architecture` |
  | `chore/` | setup, config, tooling | `chore/docker-compose-skeleton` |

## 2. Commits

- Small, focused commits with a clear message saying **what** changed and, if useful, **why**.
- Use the imperative mood: "Add retry logic to extract-bicing", not "added stuff".
- Never commit data files, passwords or `.env` files (the `.gitignore` blocks them).

## 3. Pull requests (PRs)

1. Push your branch: `git push -u origin feature/my-task`
2. Open a pull request on GitHub into `main`.
3. Describe what the PR does and how you tested it.
4. A teammate reviews it when possible (with a tight deadline, the author may merge after a self-check that the pipeline still runs).
5. Merge with **Squash and merge**, then delete the branch.

## 4. Releases (code versions)

- We use **semantic versioning**: `MAJOR.MINOR.PATCH` (e.g. `1.2.0`).
  - **MAJOR**: changes that break how the pipeline is run or the data schema.
  - **MINOR**: new features that keep things compatible (e.g. a new metric).
  - **PATCH**: bug fixes.
- Each milestone is tagged on `main`: `git tag v0.1.0 && git push --tags`

  | Tag | Milestone |
  |---|---|
  | `v0.1.0` | Repo + docker-compose skeleton + extract containers |
  | `v0.2.0` | Transform, load and Airflow DAG working end to end |
  | `v1.0.0` | Final delivery |

## 5. Container versions

- Every image is tagged with a semantic version, e.g. `extract-bicing:1.0.0`.
- `docker-compose.yml` references images by explicit version, never `latest`.
- When a container's code changes, its version number goes up.

## 6. Data versions

- **Bronze** is immutable: raw files are never edited, and each download goes in a new
  `ingest_date=YYYY-MM-DD` folder, so any run can be reproduced.
- **Silver** and **Gold** rows carry `pipeline_version` and `run_id` columns, so every
  record can be traced back to the code and the run that produced it.
- Data never goes into Git; it is recreated by running the pipeline.

## 7. Database schema versions

- Schema changes are numbered SQL migration scripts in `db/migrations/`
  (`001_create_tables.sql`, `002_add_indexes.sql`, …), applied in order by the `load` container.
- An existing migration is never edited after it is merged; changes go in a new script.
