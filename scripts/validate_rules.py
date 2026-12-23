"""Validate public rule references and download MRS files against Git snapshots."""
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import urlopen

from node_io import load_yaml

FORK = "yzzhaophys/mihomo-rules"
UPSTREAM = "MetaCubeX/meta-rules-dat"
KINDS = {"domain": "geosite", "ipcidr": "geoip"}


def references(obj):
    if isinstance(obj, dict):
        for key, value in obj.items():
            yield from references(key)
            yield from references(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from references(value)
    elif isinstance(obj, str):
        if obj.startswith("rule-set:"):
            yield from obj[9:].split(",")
        yield from re.findall(r"(?:^|\()RULE-SET,\s*([^,)]+)", obj)


def providers(config):
    items = config["rule-providers"]
    missing = {ref.strip() for ref in references(config)} - items.keys()
    if missing or not items:
        raise ValueError(f"Missing rule providers: {sorted(missing)}")
    for name, item in items.items():
        kind = KINDS[item["behavior"]]
        for repo in (FORK, UPSTREAM):
            base = f"https://raw.githubusercontent.com/{repo}/meta/geo/"
            path = item["url"].removeprefix(base)
            if (item["type"] == "http" and item["format"] == "mrs"
                    and re.fullmatch(kind + r"/[A-Za-z0-9@!_.+-]+\.mrs", path)):
                yield repo, path, item
                break
        else:
            raise ValueError(f"Invalid URL or format for {name}")


def api(endpoint):
    return json.loads(subprocess.check_output(["gh", "api", endpoint]))


def snapshot(repo):
    root = f"repos/{repo}/git/trees/"
    # The recursive root tree of MetaCubeX is truncated before geo/.
    tree = api(root + "meta")
    if repo == FORK:
        stamp = api(f"repos/{repo}/commits/{tree['sha']}")["commit"]["committer"]["date"]
        age = datetime.now(timezone.utc) - datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if any(entry["path"] == ".paused" for entry in tree["tree"]):
            print("::warning::Scheduled publication paused after rollback")
        elif age.total_seconds() > 48 * 3600:
            raise ValueError("No fresh rule publication in 48 hours")
    geo = next(entry["sha"] for entry in tree["tree"] if entry["path"] == "geo")
    result = api(root + geo + "?recursive=1")
    if result["truncated"]:
        raise ValueError(f"Incomplete tree for {repo}")
    return {entry["path"]: entry["sha"] for entry in result["tree"]}


def verify(data, expected):
    blob = b"blob %d\0" % len(data) + data
    if not data or hashlib.sha1(blob).hexdigest() != expected:
        raise ValueError("Git blob mismatch")


def download(task):
    url, expected, behavior = task
    for attempt in range(3):
        try:
            with urlopen(url, timeout=30) as response:
                data = response.read()
            verify(data, expected)
            break
        except (OSError, ValueError) as exc:
            if attempt == 2:
                raise RuntimeError(f"{url}: {exc}") from exc
            time.sleep(3 * (attempt + 1))
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp, "source.mrs")
        source.write_bytes(data)
        target = Path(tmp, "decoded")
        subprocess.run(["./mihomo", "convert-ruleset", behavior, "mrs", source, target],
                       check=True, timeout=30)
        if not target.is_file():
            raise ValueError(f"Failed to decode {url}")


def main():
    rules = list(providers(load_yaml(Path("home.yaml"))))
    counts = Counter(repo for repo, _, _ in rules)
    trees = {repo: snapshot(repo) for repo in counts}
    tasks = [(item["url"], trees[repo][path], item["behavior"]) for repo, path, item in rules]
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(download, tasks))
    report = f"Verified {len(tasks)} MRS files (Git blob and Mihomo decode). " + str(dict(counts))
    print(report)
    if "GITHUB_STEP_SUMMARY" in os.environ:
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
            print(report, file=summary)


if __name__ == "__main__":
    main()
