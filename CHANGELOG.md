# Changelog

Changes to the shared workflows, newest first. Releases follow [CONTRIBUTING.md, "Releasing the shared workflows"](CONTRIBUTING.md#releasing-the-shared-workflows); each `vX.Y.Z` also has a GitHub Release with the same notes. Releases up to v2.0.0 are documented only in [GitHub Releases](https://github.com/Orion-Digital-Solutions/.github/releases).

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
