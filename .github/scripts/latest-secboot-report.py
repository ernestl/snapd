#!/usr/bin/env python3
"""Write the latest-secboot run report to the GitHub step summary."""

import glob
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request

GROUPS = ("Packages", "Snaps", "Static checks", "Unit tests", "Nested")
NOTIFY_ENV = "LATEST_SECBOOT_NOTIFY"
WEBHOOK_ENV = "MATTERMOST_LATEST_SECBOOT_WEBHOOK_URL"
PREVIEW_BLOCKER = "[](mailto:advisory-tracker)"
STREAK = 4


def cell(value):
    return str(value or "").replace("|", "\\|").replace("\n", " ")


def classify(name):
    lowered = name.lower()
    if any(skip in lowered for skip in (
        "delete-temp", "go-channels", "snap-toolchain", "cache-build", "report",
    )):
        return None
    if "package" in lowered:
        return "Packages"
    if "static" in lowered:
        return "Static checks"
    if "unit-test" in lowered:
        return "Unit tests"
    if "spread" in lowered or "nested" in lowered:
        return "Nested"
    if "snap" in lowered:
        return "Snaps"
    return None


def go_channel(name):
    match = re.search(
        r"\d+\.\d+(?:-fips)?/(?:stable|candidate|beta|edge)|latest/stable",
        name,
    )
    return match.group(0) if match else ""


def secboot_mode(name):
    lowered = name.lower()
    if "nosecboot" in lowered:
        return "nosecboot"
    if re.search(r"\bsecboot\b", lowered):
        return "secboot"
    return ""


def snap_toolchain(name):
    # The snap toolchain is the word FIPS. The Go channel 1.23-fips is separate.
    if re.search(r"\bFIPS\b", name):
        return "FIPS"
    if re.search(r"\bdefault\b", name, re.IGNORECASE):
        return "normal"
    return ""


def snap_build(name):
    lowered = name.lower()
    if "pristine" in lowered:
        return "pristine"
    if "unit-test" not in lowered and re.search(r"\btest\b", lowered):
        return "test keys"
    return ""


def arch_of(name):
    lowered = name.lower()
    if "arm" in lowered:
        return "arm64"
    if re.search(r"amd64|ubuntu-\d", lowered):
        return "amd64"
    return ""


def package_of(name):
    match = re.search(
        r"((?:ubuntu|debian|fedora|centos|opensuse|amazon-linux|arch-linux)[\w.-]*)",
        name,
        re.IGNORECASE,
    )
    return match.group(1) if match else name


def link(job):
    name = job.get("name") or ""
    url = job.get("html_url") or ""
    label = cell(name)
    return f"[{label}]({url})" if url else label


def conclusion_of(job):
    return job.get("conclusion") or job.get("status") or "unknown"


def spread_rows(paths):
    """One row per executed spread task, preferring a failure over a pass."""
    rank = {"failed": 3, "cancelled": 2, "passed": 1, "skipped": 0}
    chosen = {}
    for path in paths:
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            print(f"cannot read {path}: {exc}", file=sys.stderr)
            continue
        for item in data.get("items") or []:
            if item.get("level") != "task" or item.get("verb") == "checking":
                continue
            if item.get("skipped"):
                result = "skipped"
            elif item.get("success"):
                result = "passed"
            else:
                result = "failed"
            name = item.get("name") or ""
            system = item.get("system") or ""
            variant = item.get("variant") or ""
            key = (name, system, variant)
            previous = chosen.get(key)
            if previous is None or rank[result] > rank[previous[0]]:
                chosen[key] = (result, name, system, variant)
    return [chosen[key] for key in sorted(chosen)]


def fetch_jobs():
    repo = os.environ["GITHUB_REPOSITORY"]
    run_id = os.environ["GITHUB_RUN_ID"]
    attempt = os.environ["GITHUB_RUN_ATTEMPT"]
    raw = subprocess.check_output(
        [
            "gh", "api", "--paginate",
            f"repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100",
        ],
        text=True,
    )
    decoder = json.JSONDecoder()
    jobs = []
    index = 0
    while index < len(raw):
        while index < len(raw) and raw[index].isspace():
            index += 1
        if index >= len(raw):
            break
        page, index = decoder.raw_decode(raw, index)
        jobs.extend(page.get("jobs") or [])
    return jobs


def secboot_version():
    try:
        with open("go.mod", encoding="utf-8") as handle:
            text = handle.read()
    except OSError:
        return "unknown"
    match = re.search(r"github\.com/snapcore/secboot\s+(\S+)", text)
    return match.group(1) if match else "unknown"


def table(headers, rows):
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(cell(column) for column in row) + " |")
    return lines


def markdown(jobs, tasks):
    grouped = {name: [] for name in GROUPS}
    failed = False
    for job in jobs:
        section = classify(job.get("name") or "")
        if section is None:
            continue
        if conclusion_of(job) in ("failure", "cancelled", "timed_out"):
            failed = True
        grouped[section].append(job)
    if any(result == "failed" for result, _, _, _ in tasks):
        failed = True

    return _render(grouped, tasks, failed)


def _package_row(job):
    name = job.get("name") or ""
    package = package_of(name)
    url = job.get("html_url") or ""
    shown = f"[{cell(package)}]({url})" if url else cell(package)
    return conclusion_of(job), shown, arch_of(name)


def _snap_row(job):
    name = job.get("name") or ""
    url = job.get("html_url") or ""
    arch = arch_of(name) or "amd64"
    shown = f"[{cell(arch)}]({url})" if url else cell(arch)
    return conclusion_of(job), shown, snap_toolchain(name), snap_build(name)


def _go_row(job, with_secboot):
    name = job.get("name") or ""
    url = job.get("html_url") or ""
    channel = go_channel(name)
    shown = f"[{cell(channel or name)}]({url})" if url else cell(channel or name)
    if with_secboot:
        return conclusion_of(job), shown, secboot_mode(name)
    return conclusion_of(job), shown


def _render(grouped, tasks, failed):
    lines = ["# Snapd with latest secboot", ""]
    lines.append(f"**Result:** {'failed' if failed else 'passed'}")
    lines.append("")
    lines.extend(table(
        ("", ""),
        (
            ("Secboot", f"`{secboot_version()}`"),
            ("Snapd", f"`{os.environ.get('GITHUB_SHA', '')}`"),
            ("Branch", f"`{os.environ.get('CLEANUP_BRANCH') or os.environ.get('GITHUB_REF_NAME', '')}`"),
        ),
    ))
    lines.append("")

    if grouped["Packages"]:
        lines.append("## Packages")
        lines.append("")
        lines.extend(table(
            ("Result", "Package", "Arch"),
            (_package_row(job) for job in grouped["Packages"]),
        ))
        lines.append("")

    if grouped["Snaps"]:
        lines.append("## Snaps")
        lines.append("")
        lines.extend(table(
            ("Result", "Arch", "Toolchain", "Build"),
            (_snap_row(job) for job in grouped["Snaps"]),
        ))
        lines.append("")

    if grouped["Static checks"]:
        lines.append("## Static checks")
        lines.append("")
        lines.extend(table(
            ("Result", "Go toolchain"),
            (_go_row(job, with_secboot=False) for job in grouped["Static checks"]),
        ))
        lines.append("")

    if grouped["Unit tests"]:
        lines.append("## Unit tests")
        lines.append("")
        lines.extend(table(
            ("Result", "Go toolchain", "Secboot"),
            (_go_row(job, with_secboot=True) for job in grouped["Unit tests"]),
        ))
        lines.append("")

    if grouped["Nested"] or tasks:
        lines.append("## Nested")
        lines.append("")
        if tasks:
            lines.extend(table(
                ("Result", "System", "Test", "Variation"),
                (
                    (result, system, name, variant)
                    for result, name, system, variant in tasks
                ),
            ))
        else:
            lines.extend(table(
                ("Result", "Group"),
                (
                    (conclusion_of(job), link(job))
                    for job in grouped["Nested"]
                ) or (("no spread results", ""),),
            ))
        lines.append("")
    return "\n".join(lines).rstrip() + "\n", failed


def is_true(value):
    return (value or "").strip().lower() == "true"


def notice_kind(current, previous):
    """Return the outcome when this run makes a streak of exactly four.

    previous is newest first. A different conclusion, including cancelled,
    resets the streak. A longer streak has already been reported.
    """
    if current not in ("success", "failure"):
        return None
    streak = 1
    for conclusion in previous:
        if conclusion != current:
            break
        streak += 1
    if streak == STREAK:
        return current
    return None


def previous_conclusions(env):
    repo = env.get("GITHUB_REPOSITORY") or ""
    run_id = str(env.get("GITHUB_RUN_ID") or "")
    raw = subprocess.check_output(
        [
            "gh", "api", "--paginate",
            f"repos/{repo}/actions/workflows/latest-secboot-ci.yaml/runs?per_page=20",
        ],
        text=True,
    )
    decoder = json.JSONDecoder()
    runs = []
    index = 0
    while index < len(raw):
        while index < len(raw) and raw[index].isspace():
            index += 1
        if index >= len(raw):
            break
        page, index = decoder.raw_decode(raw, index)
        runs.extend(page.get("workflow_runs") or [])
    conclusions = []
    for run in runs:
        if str(run.get("id") or "") == run_id:
            continue
        if run.get("status") != "completed":
            continue
        conclusions.append(run.get("conclusion") or "")
    return conclusions


def run_summary_url(env):
    run_id = env.get("GITHUB_RUN_ID") or ""
    server = (env.get("GITHUB_SERVER_URL") or "https://github.com").rstrip("/")
    repo = env.get("GITHUB_REPOSITORY") or ""
    return f"{server}/{repo}/actions/runs/{run_id}"


def mattermost_message(kind, version, url):
    if kind == "success":
        heading = "## :white_check_mark: latest-secboot: four successive successful runs"
    else:
        heading = "## :x: latest-secboot: four successive failed runs"
    return "\n".join([
        PREVIEW_BLOCKER,
        heading,
        "",
        f"Secboot: `{version}`",
        f"[Run summary]({url})",
    ])


class NotifyError(Exception):
    pass


def post_mattermost(url, message):
    request = urllib.request.Request(
        url,
        data=json.dumps({"text": message}).encode(),
        headers={
            "Content-Type": "application/json",
            "User-Agent": "snapd-latest-secboot",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            status = response.status
    except urllib.error.HTTPError as exc:
        raise NotifyError(f"HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise NotifyError(str(exc.reason)) from exc
    if status >= 300:
        raise NotifyError(f"HTTP {status}")


def notify_note(env, current, previous, version, post):
    """Return a summary note when a post is skipped or fails. None if quiet."""
    if not is_true(env.get(NOTIFY_ENV)):
        return None
    if notice_kind(current, previous) is None:
        return None
    url = (env.get(WEBHOOK_ENV) or "").strip()
    if url == "":
        return f"Mattermost post skipped: set {WEBHOOK_ENV}"
    message = mattermost_message(
        notice_kind(current, previous), version, run_summary_url(env),
    )
    try:
        post(url, message)
    except NotifyError as exc:
        return f"Mattermost post failed: {exc}"
    return None


def main():
    jobs = fetch_jobs()
    tasks = spread_rows(glob.glob("spread-results/**/results.json", recursive=True))
    body, failed = markdown(jobs, tasks)
    with open("snapd-latest-secboot-report.md", "w", encoding="utf-8") as handle:
        handle.write(body)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(body)
    print(body)
    current = "failure" if failed else "success"
    try:
        note = notify_note(
            os.environ, current, previous_conclusions(os.environ),
            secboot_version(), post_mattermost,
        )
    except subprocess.CalledProcessError as exc:
        note = f"Mattermost post skipped: cannot list earlier runs: {exc}"
    if note:
        print(note, file=sys.stderr)
        extra = "\n" + note + "\n"
        with open("snapd-latest-secboot-report.md", "a", encoding="utf-8") as handle:
            handle.write(extra)
        if summary:
            with open(summary, "a", encoding="utf-8") as handle:
                handle.write(extra)
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
