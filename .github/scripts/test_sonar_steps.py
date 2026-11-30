#!/usr/bin/env python3
"""Tests for the SonarCloud scan-argument logic of the shared workflows.

Runs the REAL `run:` scripts, read from the workflow files, the way the runner
does (`bash --noprofile --norc -eo pipefail`), against fixture directories:

  sonarcloud.yml  step `version`      (Resolve project version)
  sonarcloud.yml  step `sonar-props`  (Resolve SonarCloud scan properties)
  ci.yml          step `plan`         (sonar-projects normalisation/validation)

and checks $GITHUB_OUTPUT and the log. End-to-end cases chain plan → the
orchestrator's `with:` mapping → sonarcloud.yml inputs (with their defaults,
as GitHub applies them) → both steps, so a key the orchestrator fails to
forward shows up as a wrong scanner argument. Static checks cover the mapping.

Needs PyYAML, bash, jq and python3 >= 3.11 on PATH. Cases that need jq are
skipped when it is missing, except under CI (env CI=true), where that fails.

Usage: python .github/scripts/test_sonar_steps.py
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SONAR_WF = ROOT / ".github" / "workflows" / "sonarcloud.yml"
CI_WF = ROOT / ".github" / "workflows" / "ci.yml"

BASH = os.environ.get("TEST_BASH") or shutil.which("bash")
HAVE_JQ = shutil.which("jq") is not None
IN_CI = os.environ.get("CI", "").lower() == "true"


def load(path: Path) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


SONAR = load(SONAR_WF)
CI = load(CI_WF)
SONAR_INPUTS = SONAR[True]["workflow_call"]["inputs"]  # YAML 1.1 reads `on` as True
DEFAULT_EXCLUSIONS = SONAR_INPUTS["exclusions"]["default"]


def find_step(wf: dict, job: str, step_id: str) -> dict:
    for step in wf["jobs"][job]["steps"]:
        if step.get("id") == step_id:
            return step
    raise KeyError(f"step id '{step_id}' not found in job '{job}'")


VERSION_STEP = find_step(SONAR, "sonarcloud", "version")
PROPS_STEP = find_step(SONAR, "sonarcloud", "sonar-props")
PLAN_STEP = find_step(CI, "fast-checks", "plan")
CI_SONAR_WITH = CI["jobs"]["sonarcloud"]["with"]

# ── Minimal expression evaluation: only `${{ a.b.c }}` property paths ─────────
EXPR = re.compile(r"^\$\{\{\s*([A-Za-z0-9_.-]+)\s*\}\}$")


def resolve(expr, ctx: dict) -> str:
    """Value of a plain `${{ a.b-c.d }}` path in ctx; '' when absent (as GitHub)."""
    if not isinstance(expr, str):
        return "" if expr is None else str(expr)
    m = EXPR.match(expr.strip())
    if not m:
        return expr  # a literal
    cur = ctx
    for part in m.group(1).split("."):
        if not isinstance(cur, dict) or part not in cur:
            return ""
        cur = cur[part]
    if cur is None:
        return ""
    if isinstance(cur, bool):
        return "true" if cur else "false"
    return str(cur)


def step_env(step: dict, ctx: dict) -> dict:
    return {k: resolve(v, ctx) for k, v in (step.get("env") or {}).items()}


def sonar_inputs(passed: dict) -> dict:
    """sonarcloud.yml inputs as GitHub resolves them: passed keys as given
    (even ''), every other input at its default."""
    out = {}
    for name, spec in SONAR_INPUTS.items():
        if name in passed:
            out[name] = passed[name]
        else:
            d = spec.get("default", "")
            out[name] = ("true" if d else "false") if isinstance(d, bool) else str(d)
    return out


# ── Running a step ────────────────────────────────────────────────────────────
class Result:
    def __init__(self, rc: int, log: str, outputs: dict):
        self.rc, self.log, self.outputs = rc, log, outputs

    def __repr__(self) -> str:
        return f"rc={self.rc}\noutputs={self.outputs}\nlog:\n{self.log}"


def run_step(step: dict, env: dict, cwd: Path) -> Result:
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "step.sh"
        script.write_text(step["run"], encoding="utf-8", newline="\n")
        out_file = Path(tmp) / "github_output"
        out_file.write_text("", encoding="utf-8")
        full_env = {k: v for k, v in os.environ.items()
                    if k in ("PATH", "HOME", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR", "LANG")}
        full_env.update(env)
        full_env["GITHUB_OUTPUT"] = out_file.as_posix()
        proc = subprocess.run(
            [BASH, "--noprofile", "--norc", "-eo", "pipefail", script.as_posix()],
            cwd=cwd, env=full_env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", check=False,
        )
        outputs = {}
        for line in out_file.read_text(encoding="utf-8").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                outputs[k] = v
        return Result(proc.returncode, proc.stdout, outputs)


def write_tree(root: Path, files: dict) -> None:
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8", newline="\n")


def run_version(files: dict, **inputs) -> Result:
    """Step 1b in a fixture checkout; `inputs` are sonarcloud.yml inputs."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        write_tree(root, files)
        ctx = {"inputs": sonar_inputs({k.replace("_", "-"): v for k, v in inputs.items()})}
        return run_step(VERSION_STEP, step_env(VERSION_STEP, ctx), root)


def run_props(version: str = "", **inputs) -> Result:
    base = {"project-key": "org_proj"}
    base.update({k.replace("_", "-"): v for k, v in inputs.items()})
    ctx = {"inputs": sonar_inputs(base),
           "steps": {"version": {"outputs": {"version": version}},
                     "node": {"outputs": {"version": ""}}}}
    with tempfile.TemporaryDirectory() as tmp:
        return run_step(PROPS_STEP, step_env(PROPS_STEP, ctx), Path(tmp))


def run_plan(**inputs) -> Result:
    ctx = {"inputs": {"sonar-sources": ".", "main-branch": "main",
                      "docker-build-image": False, "docs-only-paths": ""},
           "github": {"event_name": "workflow_dispatch", "ref_name": "main",
                      "ref_type": "branch", "event": {"before": ""}}}
    ctx["inputs"].update({k.replace("_", "-"): v for k, v in inputs.items()})
    with tempfile.TemporaryDirectory() as tmp:
        return run_step(PLAN_STEP, step_env(PLAN_STEP, ctx), Path(tmp))


def scan_end_to_end(files: dict, sonar_projects: str) -> list[Result]:
    """plan → orchestrator `with:` → sonarcloud.yml steps 1b and 3, per leg."""
    import json
    plan = run_plan(sonar_projects=sonar_projects)
    assert plan.rc == 0, plan
    results = []
    for el in json.loads(plan.outputs["sonar-projects"]):
        passed = {k: resolve(v, {"matrix": {"proj": el}, "inputs": {"runner": "ubuntu-latest"}})
                  for k, v in CI_SONAR_WITH.items()}
        inputs = sonar_inputs(passed)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_tree(root, files)
            ver = run_step(VERSION_STEP, step_env(VERSION_STEP, {"inputs": inputs}), root)
            assert ver.rc == 0, ver
            ctx = {"inputs": inputs,
                   "steps": {"version": {"outputs": ver.outputs},
                             "node": {"outputs": {"version": ""}}}}
            props = run_step(PROPS_STEP, step_env(PROPS_STEP, ctx), root)
            assert props.rc == 0, props
            props.log = ver.log + props.log
            results.append(props)
    return results


# ── Test registry ─────────────────────────────────────────────────────────────
TESTS = []


def test(needs_jq: bool = False):
    def deco(fn):
        TESTS.append((fn, needs_jq))
        return fn
    return deco


def args_of(r: Result) -> str:
    return r.outputs.get("extra_args", "")


# ── Step 1b: project version ──────────────────────────────────────────────────
@test(needs_jq=True)
def version_from_package_json():
    r = run_version({"package.json": '{"name": "a", "version": "1.2.3"}'})
    assert r.rc == 0 and r.outputs == {"version": "1.2.3", "source": "package.json"}, r
    assert "SonarCloud project version: 1.2.3 (source: package.json)" in r.log, r


@test(needs_jq=True)
def version_from_base_dir_package_json():
    r = run_version({"package.json": '{"version": "9.9.9"}',
                     "apps/api/package.json": '{"version": "2.0.0-rc.1+build.5"}'},
                    base_dir="apps/api")
    assert r.outputs == {"version": "2.0.0-rc.1+build.5", "source": "package.json"}, r


@test()
def version_from_pyproject_project():
    r = run_version({"pyproject.toml": '[project]\nname = "x"\nversion = "0.4.0"\n'})
    assert r.rc == 0 and r.outputs == {"version": "0.4.0", "source": "pyproject.toml"}, r


@test()
def version_from_pyproject_poetry():
    r = run_version({"pyproject.toml": '[tool.poetry]\nname = "x"\nversion = "1.0.0b2"\n'})
    assert r.outputs == {"version": "1.0.0b2", "source": "pyproject.toml"}, r


@test()
def version_pyproject_dynamic_is_none():
    r = run_version({"pyproject.toml": '[project]\nname = "x"\ndynamic = ["version"]\n'})
    assert r.rc == 0 and r.outputs == {"version": "", "source": "none"}, r
    assert "::notice::No project version found" in r.log, r


@test()
def version_pyproject_invalid_toml_warns():
    r = run_version({"pyproject.toml": "[project\nversion = 1\n"})
    assert r.rc == 0 and r.outputs["version"] == "", r
    assert "::warning::pyproject.toml could not be parsed" in r.log, r


@test()
def version_planted_tomllib_not_imported():
    # A tomllib.py in the checkout must not shadow the stdlib (python3 -I).
    r = run_version({"pyproject.toml": '[project]\nversion = "3.1.4"\n',
                     "tomllib.py": "raise SystemExit('planted module imported')\n"})
    assert r.outputs == {"version": "3.1.4", "source": "pyproject.toml"}, r


@test()
def explicit_input_wins():
    r = run_version({"package.json": '{"version": "1.2.3"}',
                     "pyproject.toml": '[project]\nversion = "0.1.0"\n'},
                    project_version="3.0.0")
    assert r.rc == 0 and r.outputs == {"version": "3.0.0", "source": "input"}, r


@test()
def explicit_input_trailing_newline_trimmed():
    r = run_version({}, project_version="3.0.0\n")
    assert r.rc == 0 and r.outputs["version"] == "3.0.0", r


@test()
def invalid_input_fails():
    for bad in ["1.0 -Dsonar.exclusions=x", "1.0\n2.0", '"1.0"', "v1/2", "x" * 101, "1.0\t"]:
        r = run_version({}, project_version=bad)
        assert r.rc != 0, (bad, r)
        assert "::error::Input 'project-version'" in r.log, (bad, r)
        assert "version" not in r.outputs, (bad, r)


@test()
def none_found_sends_nothing():
    r = run_version({"README.md": "hi\n"})
    assert r.rc == 0 and r.outputs == {"version": "", "source": "none"}, r
    assert "::notice::No project version found" in r.log, r


@test(needs_jq=True)
def invalid_detected_version_warns_not_fails():
    r = run_version({"package.json": '{"version": "1.0 -Dsonar.exclusions=x"}',
                     "pyproject.toml": '[project]\nversion = "0.1.0"\n'})
    assert r.rc == 0 and r.outputs == {"version": "", "source": "none"}, r
    assert "::warning::package.json declares a version that is not usable" in r.log, r


@test(needs_jq=True)
def package_json_without_version_falls_through():
    r = run_version({"package.json": '{"name": "tooling", "private": true}',
                     "pyproject.toml": '[project]\nversion = "0.1.0"\n'})
    assert r.outputs == {"version": "0.1.0", "source": "pyproject.toml"}, r


@test(needs_jq=True)
def package_json_invalid_json_warns():
    r = run_version({"package.json": "{not json"})
    assert r.rc == 0 and r.outputs["version"] == "", r
    assert "::warning::package.json is not valid JSON" in r.log, r


@test()
def extra_args_version_left_alone():
    r = run_version({"package.json": '{"version": "1.2.3"}'},
                    sonar_extra_args="-Dsonar.x=y -Dsonar.projectVersion=7.0")
    assert r.rc == 0 and r.outputs == {"version": "", "source": "sonar-extra-args"}, r


@test()
def properties_file_version_left_alone():
    r = run_version({"apps/web/sonar-project.properties": "sonar.projectKey=k\nsonar.projectVersion = 5.0\n",
                     "apps/web/package.json": '{"version": "1.2.3"}'},
                    base_dir="apps/web")
    assert r.outputs == {"version": "", "source": "sonar-project.properties"}, r


@test()
def version_from_single_csproj():
    r = run_version({"Api.csproj": '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup>'
                                   '<TargetFramework>net8.0</TargetFramework><Version>2.3.4</Version>'
                                   '</PropertyGroup></Project>'})
    assert r.outputs == {"version": "2.3.4", "source": "Api.csproj"}, r


@test()
def several_csproj_not_guessed():
    proj = '<Project><PropertyGroup><Version>1.0.0</Version></PropertyGroup></Project>'
    r = run_version({"A.csproj": proj, "B.csproj": proj})
    assert r.rc == 0 and r.outputs["source"] == "none", r


@test()
def version_from_pom():
    pom = ('<project xmlns="http://maven.apache.org/POM/4.0.0"><modelVersion>4.0.0</modelVersion>'
           '<parent><version>9.0.0</version></parent><artifactId>a</artifactId>'
           '<version>1.5.0-SNAPSHOT</version></project>')
    r = run_version({"pom.xml": pom})
    assert r.outputs == {"version": "1.5.0-SNAPSHOT", "source": "pom.xml"}, r


@test()
def version_from_pom_parent():
    pom = '<project><parent><version>9.0.0</version></parent><artifactId>a</artifactId></project>'
    r = run_version({"pom.xml": pom})
    assert r.outputs == {"version": "9.0.0", "source": "pom.xml"}, r


@test()
def pom_placeholder_warns():
    r = run_version({"pom.xml": "<project><version>${revision}</version></project>"})
    assert r.rc == 0 and r.outputs["version"] == "", r
    assert "::warning::pom.xml declares a version that is not usable" in r.log, r


@test()
def pom_entity_bomb_refused():
    bomb = ('<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol">'
            + "".join(f'<!ENTITY lol{i} "{("&lol" + (str(i - 1) if i > 1 else "") + ";") * 10}">'
                      for i in range(1, 10))
            + ']><project><version>&lol9;</version></project>')
    r = run_version({"pom.xml": bomb})
    assert r.rc == 0 and r.outputs["version"] == "", r


@test(needs_jq=True)
def symlinked_manifest_ignored():
    with tempfile.TemporaryDirectory() as tmp:
        try:
            os.symlink(Path(tmp) / "x", Path(tmp) / "y")
        except (OSError, NotImplementedError):
            print("    (symlinks unavailable here; case skipped)")
            return
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "elsewhere.json").write_text('{"version": "6.6.6"}', encoding="utf-8")
        os.symlink(root / "elsewhere.json", root / "package.json")
        ctx = {"inputs": sonar_inputs({})}
        r = run_step(VERSION_STEP, step_env(VERSION_STEP, ctx), root)
        assert r.rc == 0 and r.outputs == {"version": "", "source": "none"}, r


# ── Step 3: scanner arguments ─────────────────────────────────────────────────
@test()
def props_version_before_extra_args():
    r = run_props(version="1.2.3", sonar_extra_args="-Dsonar.projectVersion=override")
    a = args_of(r)
    assert r.rc == 0 and "-Dsonar.projectVersion=1.2.3 " in a, r
    assert a.index("-Dsonar.projectVersion=1.2.3") < a.index("-Dsonar.projectVersion=override"), r
    assert "Scanner arguments: " in r.log, r


@test()
def props_no_version_no_arg():
    r = run_props(version="")
    assert r.rc == 0 and "projectVersion" not in args_of(r), r


@test()
def props_invalid_resolved_version_fails():
    r = run_props(version="1.0 -Dsonar.x=y")
    assert r.rc != 0 and "::error::Resolved project version" in r.log, r


@test()
def props_default_exclusions_unchanged():
    r = run_props()
    assert r.rc == 0 and f"-Dsonar.exclusions={DEFAULT_EXCLUSIONS} " in args_of(r), r


@test()
def props_exclusions_input_replaces_defaults():
    r = run_props(exclusions="a/**,b/**")
    assert r.rc == 0 and "-Dsonar.exclusions=a/**,b/** " in args_of(r), r


@test()
def props_additional_exclusions_merged():
    r = run_props(additional_exclusions=" **/*.spec.ts , **/*.test.*,,**/vendor/**,**/*.spec.ts")
    want = f"-Dsonar.exclusions={DEFAULT_EXCLUSIONS},**/*.spec.ts,**/*.test.* "
    assert r.rc == 0 and want in args_of(r), r


@test()
def props_exclusion_with_space_or_quote_fails():
    for bad in ["**/my dir/**", '**/a"b/**', "x -Dsonar.foo=bar"]:
        r = run_props(additional_exclusions=bad)
        assert r.rc != 0 and "::error::Exclusion pattern" in r.log, (bad, r)


# ── ci.yml: plan step ─────────────────────────────────────────────────────────
@test(needs_jq=True)
def plan_keeps_new_keys():
    import json
    r = run_plan(sonar_projects=json.dumps([
        {"key": "k1", "base-dir": "apps/api", "project-version": "1.0.0",
         "exclusions": "**/*.spec.ts"},
        {"key": "k2", "base-dir": "apps/web"}]))
    assert r.rc == 0, r
    els = json.loads(r.outputs["sonar-projects"])
    assert els[0]["project-version"] == "1.0.0" and els[0]["exclusions"] == "**/*.spec.ts", r
    assert "project-version" not in els[1], r


@test(needs_jq=True)
def plan_rejects_non_string_keys():
    import json
    for bad, msg in [({"project-version": 1.2}, '"project-version" in \'sonar-projects\' must be a string'),
                     ({"exclusions": ["**/*.spec.ts"]}, '"exclusions" in \'sonar-projects\' must be a string')]:
        el = {"key": "k1"}
        el.update(bad)
        r = run_plan(sonar_projects=json.dumps([el]))
        assert r.rc != 0 and msg in r.log, (bad, r)
    r = run_plan(sonar_projects='["k1"]')
    assert r.rc != 0 and "must be a JSON object" in r.log, r


@test(needs_jq=True)
def plan_single_project_version():
    import json
    r = run_plan(sonar_project_key="k", sonar_project_version="2.1.0")
    assert r.rc == 0 and json.loads(r.outputs["sonar-projects"])[0]["project-version"] == "2.1.0", r
    r = run_plan(sonar_project_key="k")
    assert r.rc == 0 and json.loads(r.outputs["sonar-projects"])[0]["project-version"] == "", r


# ── End to end: plan → orchestrator mapping → sonarcloud.yml ──────────────────
@test(needs_jq=True)
def e2e_monorepo_version_and_exclusions():
    import json
    files = {"apps/api/package.json": '{"name": "api", "version": "4.5.6"}',
             "apps/web/package.json": '{"name": "web", "private": true}',
             "package.json": '{"version": "0.0.1"}'}
    api, web = scan_end_to_end(files, json.dumps([
        {"key": "o_api", "base-dir": "apps/api", "sources": "src",
         "exclusions": "**/*.spec.ts,**/*.test.*"},
        {"key": "o_web", "base-dir": "apps/web", "sources": "src"}]))
    assert "-Dsonar.projectVersion=4.5.6 " in args_of(api), api
    assert f"-Dsonar.exclusions={DEFAULT_EXCLUSIONS},**/*.spec.ts,**/*.test.* " in args_of(api), api
    # No version in apps/web: no projectVersion and a notice; default exclusions.
    assert "projectVersion" not in args_of(web) and "::notice::No project version found" in web.log, web
    assert f"-Dsonar.exclusions={DEFAULT_EXCLUSIONS} " in args_of(web), web


@test(needs_jq=True)
def e2e_element_version_wins():
    import json
    (leg,) = scan_end_to_end({"apps/api/package.json": '{"version": "4.5.6"}'}, json.dumps([
        {"key": "o_api", "base-dir": "apps/api", "project-version": "2026.11.30"}]))
    assert "-Dsonar.projectVersion=2026.11.30 " in args_of(leg), leg


# ── Static: the orchestrator forwards every element key ───────────────────────
ELEMENT_TO_INPUT = {
    "key": "project-key", "project-name": "project-name", "project-version": "project-version",
    "base-dir": "base-dir", "sources": "sources", "exclusions": "additional-exclusions",
    "python-version": "python-version", "node-version": "node-version",
    "java-version": "java-version", "python-coverage-report": "python-coverage-report",
    "js-coverage-report": "js-coverage-report", "coverage-artifact": "coverage-artifact",
    "sonar-extra-args": "sonar-extra-args",
}


@test()
def static_every_element_key_forwarded():
    for el_key, inp in ELEMENT_TO_INPUT.items():
        got = CI_SONAR_WITH.get(inp, "")
        assert re.fullmatch(r"\$\{\{\s*matrix\.proj\." + re.escape(el_key) + r"\s*\}\}", str(got)), \
            f"ci.yml sonarcloud job: `{inp}` should be ${{{{ matrix.proj.{el_key} }}}}, got {got!r}"
    # `exclusions` must not be passed: an absent key would evaluate to '' and
    # wipe the default exclusion list.
    assert "exclusions" not in CI_SONAR_WITH


@test()
def static_with_keys_are_inputs():
    unknown = set(CI_SONAR_WITH) - set(SONAR_INPUTS)
    assert not unknown, f"ci.yml passes inputs sonarcloud.yml does not declare: {unknown}"


@test()
def static_element_keys_documented():
    text = CI_WF.read_text(encoding="utf-8")
    for el_key in ELEMENT_TO_INPUT:
        assert f'"{el_key}"' in text, f'sonar-projects key "{el_key}" missing from ci.yml comments'


def main() -> int:
    if not BASH:
        print("bash not found", file=sys.stderr)
        return 2
    if not HAVE_JQ and IN_CI:
        print("jq not found (required under CI)", file=sys.stderr)
        return 2
    failed = skipped = 0
    for fn, needs_jq in TESTS:
        name = fn.__name__
        if needs_jq and not HAVE_JQ:
            print(f"SKIP  {name} (jq not found)")
            skipped += 1
            continue
        try:
            fn()
            print(f"ok    {name}")
        except Exception:  # noqa: BLE001 - report every failure
            failed += 1
            print(f"FAIL  {name}")
            traceback.print_exc(limit=1)
    print(f"\n{len(TESTS) - failed - skipped} passed, {failed} failed, {skipped} skipped")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
