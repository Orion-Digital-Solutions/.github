# Changelog

Changes to the shared workflows, newest first. Releases follow [CONTRIBUTING.md, "Releasing the shared workflows"](CONTRIBUTING.md#releasing-the-shared-workflows); each `vX.Y.Z` also has a GitHub Release with the same notes. Releases up to v2.0.0 are documented only in [GitHub Releases](https://github.com/Orion-Digital-Solutions/.github/releases).

## v3.0.0 (2026-12-15)

**Breaking:** callers of `ci.yml` and `license-compliance.yml` must add `packages: read` to their `permissions:` block before moving to `@v3`, or the run fails at start-up. Everything else is unchanged: same inputs, secrets and check names. `@v2` is not affected and keeps v2.2.0. See [MIGRATION.md, "Migrating from v2 to v3"](MIGRATION.md#migrating-from-v2-to-v3).

### Changed

- **The licence install command can read private GitHub Packages with the repository's own token.** The licence job (`Fast checks` in `ci.yml`, `OSS License Compliance` in `license-compliance.yml`) now requests `packages: read`, and its token is exported to `license-install-command` / `install-command` as `NODE_AUTH_TOKEN`. No PAT needed for packages published from the repository or that give it access under **Manage Actions access**.
- `PACKAGES_TOKEN` is now only an override, for packages or registries the job token cannot read.

### Fixed

- v2.2.0 documented passing `${{ secrets.GITHUB_TOKEN }}` as `PACKAGES_TOKEN`. That cannot work: a token passed into a reusable workflow carries the called job's permissions, and the v2 licence job had no `packages` scope, so pnpm failed with `ERR_PNPM_TARBALL_URL_MISMATCH` on private packages. Callers that did this can drop the secret on v3.

### Security

- Every install command now receives a token: the caller's own repository-scoped token, limited to the licence job's permissions (`contents: read`, `security-events: write`, `actions: read`, `packages: read`). The CI gate still reads the secret and dependency verdicts from outputs written before the command runs.

### Docs

- README, templates and ADOPTING now use `@v3` and the `packages: read` permission; new MIGRATION section "Migrating from v2 to v3".

## v2.2.0 (2026-12-15)

Backward compatible: one new optional secret, no new permissions. Callers on `@v2` get this when `v2` moves; nothing to change unless you need it.

### Added

- **Private packages in the licence install command.** New optional secret `PACKAGES_TOKEN` on `ci.yml` and `license-compliance.yml`. When set, it is exported as `NODE_AUTH_TOKEN` to `license-install-command` / `install-command` only, so a command such as `npm ci` can install private npm packages (for example from GitHub Packages) before the licence scan.
  - `licence-scan` action: new input `registry-token`. Blank (default): `NODE_AUTH_TOKEN` is not set, so behaviour is unchanged.
  - Job permissions are unchanged. Granting `packages: read` to `fast-checks` instead would have made every caller whose `permissions:` block lacks it fail at start-up.
  - `install-command` is caller code; it now receives the caller's own token. The CI gate still reads the secret and dependency verdicts from outputs written before that command runs, so it cannot change them.

### Docs

- README: `PACKAGES_TOKEN` in "Other org secrets" and a "Private packages" note under "License compliance only". MIGRATION secrets table and both caller templates list it as optional.

## v2.1.0 (2026-11-30)

Backward compatible: no new required inputs. Callers on `@v2` get this when `v2` moves; nothing to change.

### Added

- **SonarCloud project version.** Every scan now sends `sonar.projectVersion` when one is found, so projects using the "Previous version" New Code definition get a real new-code period. Previously every analysis had no version, so that period never restarted.
  - `sonarcloud.yml`: new input `project-version`. Blank (default): read from `base-dir`'s `package.json` → `pyproject.toml` (`[project]`, then `[tool.poetry]`) → a single `*.csproj` → `pom.xml`. Not overridden when `sonar-extra-args` or `sonar-project.properties` already sets it. Nothing found: a notice, never a failure.
  - `ci.yml`: new input `sonar-project-version` (single-project path) and `"project-version"` key in `sonar-projects` elements.
  - Values must match `^[0-9A-Za-z._+-]{1,100}$`. An invalid input fails the scan; an invalid value read from a manifest is ignored with a warning.
- `sonarcloud.yml`: new input `additional-exclusions`, appended to `exclusions` (whose default list is kept).
- The scan properties step logs the full scanner arguments.
- `Lint workflows`: new `sonar-steps` job that runs the real SonarCloud and plan step scripts against fixtures (`.github/scripts/test_sonar_steps.py`).

### Fixed

- **`exclusions` in `sonar-projects` elements was ignored.** The orchestrator never passed it to the scan, so the default list was used. In one monorepo about 46k lines of colocated `*.spec.ts` / `*.test.*` files were analysed and counted against the organisation's lines-of-code plan. The key is now forwarded and **added** to the default exclusion list. Callers that set it will see those files leave the analysis (and their LOC count) on the next scan.
- Exclusion lists are normalised: entries are trimmed, empty and duplicate entries dropped. An entry containing whitespace or a quote now fails with a clear error. Before, it was split into stray scanner arguments.
- `sonar-projects` validation: each element must be a JSON object, and `"project-version"` / `"exclusions"` must be strings.

### Docs

- README: "Project version" section; corrected "SonarCloud exclusions": `sonar.exclusions` in `sonar-project.properties` has no effect, because the workflow always passes `-Dsonar.exclusions` on the command line, which takes precedence.
