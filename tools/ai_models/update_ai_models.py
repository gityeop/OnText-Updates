#!/usr/bin/env python3
"""Keeps ai-models.json current with the OpenAI, Anthropic and Google deprecation pages.

ai-models.json holds the model OnText uses by default for each provider and the models each provider has shut
down. This script reads the three deprecation pages, rebuilds the retired lists from them and, when a default is
listed as retiring or retired, moves it to the replacement the page names.

It writes the file only when every page was read and parsed and the result is valid. On any failure it leaves the
file as it is, prints what failed and exits with status 1.
"""

import argparse
import datetime
import json
import re
import sys
import urllib.request
from dataclasses import dataclass

SOURCES = {
    "chatgpt": "https://developers.openai.com/api/docs/deprecations.md",
    "claude": "https://platform.claude.com/docs/en/about-claude/model-deprecations.md",
    "gemini": "https://aistudio.google.com/docs/deprecations.md",
}

# What a model name of each provider looks like, and the fewest models its page must yield. A page that parses to
# less than this has changed shape, and its result is not trusted.
MODEL_PATTERN = {
    "chatgpt": re.compile(r"^(gpt-|o\d|chatgpt-)[a-z0-9.\-]*$"),
    "claude": re.compile(r"^claude-[a-z0-9.\-]+$"),
    "gemini": re.compile(r"^gemini-[a-z0-9.\-]+$"),
}
MINIMUM_MODELS = {"chatgpt": 40, "claude": 10, "gemini": 20}

MODEL_ID = re.compile(r"^[a-z0-9][a-z0-9.\-]*$")
MONTHS = {
    name: number
    for number, names in enumerate(
        [
            ("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"), ("may",),
            ("jun", "june"), ("jul", "july"), ("aug", "august"), ("sep", "sept", "september"),
            ("oct", "october"), ("nov", "november"), ("dec", "december"),
        ],
        start=1,
    )
    for name in names
}
DATE = re.compile(r"\b([A-Za-z]{3,9})\.? (\d{1,2}), (\d{4})\b")
HTML_TABLE = re.compile(r"<table\b.*?</table>", re.DOTALL | re.IGNORECASE)
HTML_ROW = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.DOTALL | re.IGNORECASE)
HTML_CELL = re.compile(r"<t[hd]\b[^>]*>(.*?)</t[hd]>", re.DOTALL | re.IGNORECASE)


class UpdateError(Exception):
    """A page could not be read or parsed, or the result is not safe to publish."""


@dataclass
class Model:
    """What a deprecation page says about one model."""

    retired: bool = False  # Requests to it fail.
    retiring: bool = False  # It has a shutdown date or is marked deprecated, whether or not it still answers.
    replacement: str | None = None


def parse_date(text):
    """The first "Month D, YYYY" date in text, or None."""
    match = DATE.search(text)
    if not match:
        return None
    month = MONTHS.get(match.group(1).lower())
    if not month:
        return None
    try:
        return datetime.date(int(match.group(3)), month, int(match.group(2)))
    except ValueError:
        return None


def backticked(text):
    """The model names written in backticks in text, in order."""
    return [token for token in re.findall(r"`([^`]+)`", text) if MODEL_ID.match(token)]


def table_rows(lines):
    """The data rows of the pipe tables in lines, each as (header cells, row cells)."""
    header = None
    for line in lines:
        line = line.strip()
        if not line.startswith("|"):
            header = None
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if all(re.fullmatch(r":?-+:?", cell) for cell in cells):
            continue
        if header is None:
            header = [cell.lower() for cell in cells]
            continue
        if len(cells) == len(header):
            yield header, cells


def record(models, name, *, retired, retiring, replacement):
    model = models.setdefault(name, Model())
    model.retired = model.retired or retired
    model.retiring = model.retiring or retiring or retired
    if replacement and replacement != name and not model.replacement:
        model.replacement = replacement


def parse_openai(text, today):
    """Models from the "Upcoming deprecations" and "Past deprecations" tables. A model is retired from its shutdown
    date on, even while the page still lists it as upcoming."""
    models = {}
    for header, cells in table_rows(text.splitlines()):
        if "shutdown date" not in header:
            continue
        affected = next((i for i, title in enumerate(header) if title.startswith("affected model")), None)
        replacement = next((i for i, title in enumerate(header) if "replacement" in title), None)
        if affected is None or replacement is None:
            continue
        shutdown = parse_date(cells[header.index("shutdown date")])
        if shutdown is None:
            continue
        replacements = backticked(cells[replacement])
        for name in backticked(cells[affected]):
            record(
                models, name,
                retired=shutdown <= today, retiring=True,
                replacement=replacements[0] if replacements else None,
            )
    return models


def parse_anthropic(text, today):
    """Models from the "Model status" table and the "Deprecation history" tables. A dated model ID also covers the
    same ID without its date."""
    models = {}
    for header, cells in table_rows(text.splitlines()):
        if header[:2] == ["api model name", "current state"]:
            names = backticked(f"`{cells[0]}`")
            state = cells[1].lower()
            for name in names:
                record(models, name, retired=state == "retired", retiring=state == "deprecated", replacement=None)
        elif header == ["retirement date", "deprecated model", "recommended replacement"]:
            retirement = parse_date(cells[0])
            replacements = backticked(cells[2])
            for name in backticked(cells[1]):
                record(
                    models, name,
                    retired=retirement is not None and retirement <= today, retiring=True,
                    replacement=replacements[0] if replacements else None,
                )
    for name, model in list(models.items()):
        alias = re.sub(r"-\d{8}$", "", name)
        if alias != name and alias not in models:
            models[alias] = Model(model.retired, model.retiring, model.replacement)
    return models


def html_table_to_block(match):
    """An HTML table, matched by HTML_TABLE, rewritten as the `{% table %}` block parse_google reads."""
    rows = [
        "\n".join("* " + " ".join(cell.split()) for cell in HTML_CELL.findall(row))
        for row in HTML_ROW.findall(match.group())
    ]
    return "\n".join(["{% table %}", "\n---\n".join(rows), "{% /table %}"])


def parse_google(text, today):
    """Models from the page's tables, which are HTML tables or, before December 2026, `{% table %}` blocks. A model
    whose requests Google routes to its replacement still answers, so it is retiring but not retired."""
    models = {}
    deprecated_section = False
    rows = None  # The rows of the table being read; each row is a list of cells.
    for line in HTML_TABLE.sub(html_table_to_block, text).splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            deprecated_section = "deprecated" in stripped.lower()
        elif stripped.startswith("{% table %}"):
            rows = [[]]
        elif stripped.startswith("{% /table %}"):
            for cells in (rows or [])[1:]:
                if len(cells) != 4:
                    continue
                names = backticked(cells[0])
                if not names:
                    continue
                shutdown = parse_date(cells[2])
                note = cells[3].lower()
                routed = "route" in note
                replacements = [] if note.startswith("none") else backticked(cells[3])
                record(
                    models, names[0],
                    retired=shutdown is not None and shutdown <= today and not routed,
                    retiring=(
                        shutdown is not None or deprecated_section
                        or "deprecated" in note or "no longer available" in note
                    ),
                    replacement=next((name for name in replacements if name != names[0]), None),
                )
            rows = None
        elif rows is not None:
            if stripped == "---":
                rows.append([])
            elif stripped.startswith("*"):
                rows[-1].append(stripped[1:].strip())
            elif stripped and rows[-1]:
                rows[-1][-1] += " " + stripped
    return models


PARSERS = {"chatgpt": parse_openai, "claude": parse_anthropic, "gemini": parse_google}


def next_default(provider, default, models):
    """The default to use: unchanged while its page does not list it as retiring, else the replacement the page
    names, followed until it reaches a model that is not retiring."""
    seen = {default}
    while default in models and models[default].retiring:
        replacement = models[default].replacement
        if not replacement:
            raise UpdateError(f"{provider}: {default} is retiring and its page names no replacement model")
        if replacement in seen:
            raise UpdateError(f"{provider}: the replacements for {default} lead back to it")
        seen.add(replacement)
        default = replacement
    return default


def build(current, pages, today):
    """The new file contents from the current file and the three pages' text."""
    result = {"schema": 1, "updated": current.get("updated", ""), "defaults": {}, "retired": {}}
    for provider in SOURCES:
        default = current.get("defaults", {}).get(provider, "")
        if not default:
            raise UpdateError(f"{provider}: the current file has no default model")
        models = PARSERS[provider](pages[provider], today)
        relevant = {name: model for name, model in models.items() if MODEL_PATTERN[provider].match(name)}
        if len(relevant) < MINIMUM_MODELS[provider]:
            raise UpdateError(
                f"{provider}: parsed {len(relevant)} models from {SOURCES[provider]}, expected at least "
                f"{MINIMUM_MODELS[provider]}; the page layout has probably changed"
            )
        result["defaults"][provider] = next_default(provider, default, models)
        result["retired"][provider] = sorted(name for name, model in relevant.items() if model.retired)

    validate(result)
    if (result["defaults"], result["retired"]) != (current.get("defaults"), current.get("retired")):
        result["updated"] = today.isoformat()
    return result


def validate(result):
    """Refuses a result that would leave a provider with no usable default."""
    for provider in SOURCES:
        default = result["defaults"].get(provider, "")
        if not default:
            raise UpdateError(f"{provider}: the result has no default model")
        if not MODEL_PATTERN[provider].match(default):
            raise UpdateError(f"{provider}: the default {default!r} does not look like a {provider} model name")
        if default in result["retired"].get(provider, []):
            raise UpdateError(f"{provider}: the default {default} is in the retired list")


def fetch(url):
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; ai-models-updater)"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.read().decode("utf-8")
    except Exception as error:  # Any failure to read a page is reported the same way.
        raise UpdateError(f"could not read {url}: {error}") from error


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", default="ai-models.json", help="the model file to update")
    parser.add_argument("--pages-dir", help="read <provider>.md from this folder instead of the web")
    parser.add_argument("--today", help="the date to compare shutdown dates with, as YYYY-MM-DD (default: today, UTC)")
    args = parser.parse_args()

    today = (
        datetime.date.fromisoformat(args.today) if args.today
        else datetime.datetime.now(datetime.timezone.utc).date()
    )
    fixture_names = {"chatgpt": "openai", "claude": "anthropic", "gemini": "google"}
    try:
        with open(args.file, encoding="utf-8") as file:
            current = json.load(file)
        pages = {}
        for provider, url in SOURCES.items():
            if args.pages_dir:
                with open(f"{args.pages_dir}/{fixture_names[provider]}.md", encoding="utf-8") as file:
                    pages[provider] = file.read()
            else:
                pages[provider] = fetch(url)
        result = build(current, pages, today)
    except (UpdateError, OSError, ValueError) as error:
        print(f"ai-models.json was left unchanged: {error}", file=sys.stderr)
        return 1

    if result == current:
        print("ai-models.json is up to date.")
        return 0
    with open(args.file, "w", encoding="utf-8") as file:
        json.dump(result, file, indent=2)
        file.write("\n")
    print(f"ai-models.json updated: defaults {result['defaults']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
