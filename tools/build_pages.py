"""Validate release files and export only the public Android download tree."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://digoria-game.github.io/digoria-updates"
ALIASES = {"stable": ("Digoria.apk", "Glubina.apk"), "beta": ("Digoria-beta.apk", "Glubina-beta.apk")}
# Links already sent to players or stored in earlier manifests must continue to work.
OLD_LINKS = {"v3.16": "Glubina-3.16.apk", "v3.16-beta.1": "Glubina-3.16-beta.1.apk",
             "v3.16.1": "Digoria-3.16.1.apk", "v3.16.1-beta.1": "Digoria-3.16.1-beta.1.apk",
             "v3.17": "Digoria-3.17.apk", "v3.18": "Digoria-3.18.apk"}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def regular(file):
    require(file.is_file() and not file.is_symlink(), f"Missing or unsafe file: {file}")
    return file


FIELDS = {"tag","version","versionCode","summary","channel","apkUrl","sha256"}
POLICY = {"priority","minimumVersionCode","notifyVersionCode","history"}


def metadata(path):
    raw = regular(path).read_bytes()
    require(len(raw) <= 32768, f"Manifest too large: {path}")
    obj = json.loads(raw)
    require(isinstance(obj,dict) and set(obj) in (FIELDS, FIELDS | POLICY),
            f"Unexpected manifest keys: {path}")
    tag = obj["tag"]
    require(isinstance(tag,str) and re.fullmatch(r"v[0-9]+(?:\.[0-9]+){1,2}(?:-beta\.[0-9]+)?",tag)
            and obj["version"] == tag[1:] and obj["channel"] == ("beta" if "-beta." in tag else "stable")
            and type(obj["versionCode"]) is int and obj["versionCode"] > 0, f"Invalid version: {path}")
    require(isinstance(obj["summary"],str) and obj["summary"].strip()
            and len(obj["summary"].encode("utf-16-le")) <= 3000,
            f"Invalid summary: {path}")
    if tag not in OLD_LINKS:
        code = obj["versionCode"]
        require(set(obj) == FIELDS | POLICY and obj["priority"] in ("normal","important","critical"),
                f"Missing or invalid priority: {tag}")
        for field, mode in (("minimumVersionCode","important"),("notifyVersionCode","critical")):
            threshold = obj[field]
            require(type(threshold) is int and 0 <= threshold <= code
                    and (threshold == code) == (obj["priority"] == mode), f"Invalid {field}: {tag}")
    else:
        require(set(obj) == FIELDS, f"Unexpected changes to legacy manifest: {tag}")
    return obj


def export_history(root, archived, result):
    """Only serve pages matching the last three public summaries at each release."""
    for channel in ALIASES:
        records = sorted((m for m,_ in archived.values() if m["channel"] == channel),
                         key=lambda m: m["versionCode"])
        ranges, recent = [], []
        for i, current in enumerate(records):
            if current["tag"] in OLD_LINKS:
                continue
            require(i > 0, "Missing baseline")
            old = records[i-1]
            code = old["versionCode"]
            if ranges and ranges[-1][1] == code-1:
                ranges[-1][1] = code
            else:
                ranges.append([code, code])
            recent = [{k:old[k] for k in ("version","versionCode","summary")}, *recent[:2]]
            for field, mode in (("minimumVersionCode","important"),("notifyVersionCode","critical")):
                expected = current["versionCode"] if current["priority"] == mode else old.get(field,0)
                require(current[field] == expected, f"Inconsistent {field}")
            expected = {"ranges":ranges, "recent":recent}
            require(json.dumps(current["history"], sort_keys=True) == json.dumps(expected, sort_keys=True),
                    "Invalid release history")
            page = f"notes/{channel}-{code}.json"
            path = regular(root/page)
            require(not path.parent.is_symlink() and path.stat().st_size <= 32768,
                    "Invalid notes path or size")
            require(json.dumps(json.loads(path.read_bytes()), sort_keys=True) == json.dumps(recent, sort_keys=True),
                    "Unexpected release notes")
            result[page] = path


def verify(file, obj):
    require(0 < regular(file).stat().st_size <= 128*1024*1024, f"Invalid APK size: {file}")
    require(hashlib.sha256(file.read_bytes()).hexdigest() == obj["sha256"], f"Wrong SHA-256: {file}")


def changelog(manifests):
    """Render the public history solely from published summaries, newest stable first on ties."""
    ordered = sorted(manifests, key=lambda m: (m["versionCode"], m["channel"] == "stable"), reverse=True)
    sections = ["# История обновлений Digoria"]
    for meta in ordered:
        tag = meta["tag"]
        sections.append(f"## [{tag}](releases/{tag}/release.md)")
        sections.append(meta["summary"])
    return ("\n\n".join(sections) + "\n").encode("utf-8")


def exports(root):
    """Allow a staged cutover. The first deployment also works on the previous flat tree."""
    result = {}
    archive = root / "releases"
    current = {c: metadata(root / (c+".json")) for c in ALIASES}
    archived = {}
    seen = set()
    require(not archive.is_symlink(), "Invalid releases directory")
    if archive.exists():
        require(not list(root.glob("*.apk")), "Unexpected loose APKs")
        for folder in sorted(archive.iterdir()):
            require(folder.is_dir() and not folder.is_symlink(), f"Unexpected entry {folder}")
            index = folder / "manifest.json"
            meta = metadata(index)
            tag = meta["tag"]
            require(tag == folder.name, f"Tag mismatch: {folder}")
            name = OLD_LINKS.get(tag, "Digoria-"+meta["version"]+".apk")
            apk = folder / name
            notes = regular(folder / "release.md")
            require(notes.read_bytes() == (meta["summary"] + "\n").encode("utf-8"),
                    f"Release notes differ from summary: {tag}")
            require(set(folder.iterdir()) == {index,apk,notes}, f"Unexpected files: {folder}")
            require(meta["apkUrl"] == BASE+"/"+apk.relative_to(root).as_posix(), f"Wrong apkUrl: {tag}")
            identity = meta["channel"], meta["versionCode"]
            require(identity not in seen, f"Duplicate versionCode: {tag}")
            seen.add(identity)
            verify(apk,meta)
            archived[tag] = (meta,apk)
            for path in (apk,index,notes):
                result[path.relative_to(root).as_posix()] = path
            if tag in OLD_LINKS:
                result[name] = apk
        require(OLD_LINKS.keys() <= archived.keys(), "Missing historical downloads")
        export_history(root, archived, result)
        history = regular(root / "CHANGELOG.md")
        require(history.read_bytes() == changelog(meta for meta, _ in archived.values()),
                "CHANGELOG.md differs from archived releases")
        result[history.name] = history
    else:
        for name in OLD_LINKS.values():
            result[name] = regular(root/name)
    for channel,names in ALIASES.items():
        meta = current[channel]
        require(meta["channel"] == channel, "Channel mismatch")
        if archive.exists():
            require(meta["tag"] in archived, "Current tag is missing")
            saved,apk = archived[meta["tag"]]
            require(saved == meta, "Channel pointer differs from the archived manifest")
            require(meta["versionCode"] == max(n for c,n in seen if c == channel), "Stale channel")
        else:
            name = OLD_LINKS.get(meta["tag"],"Digoria-"+meta["version"]+".apk")
            require(meta["apkUrl"] == BASE+"/"+name, "Wrong legacy URL")
            apk = root/name
            verify(apk,meta)
            result[name] = apk
            for alias in names:
                verify(root/alias,meta)
        result[channel+".json"] = root/(channel+".json")
        for name in names:
            result[name] = apk
    routing = root / "digoria-routing-v1.json"
    if routing.exists() or routing.is_symlink():
        data = regular(routing).read_bytes()
        require(len(data)<=1024, "Routing policy too large")
        policy = json.loads(data)
        require(isinstance(policy,dict) and set(policy)=={"scope","mode","revision"}
                and policy["scope"]=="digoria-routing-v1" and policy["mode"] in ("mine1","mine2","auto")
                and type(policy["revision"]) is int and 0 < policy["revision"] <= 2147483647,
                "Invalid routing policy")
        result[routing.name] = routing
    directory = root / "digoria-servers-v1.json"
    if directory.exists():
        result[directory.name] = regular(directory)
    return result, current["stable"]["version"]


def build(root, output=None):
    files,version = exports(root)
    if output is not None:
        require(not output.is_symlink() and (not output.exists() or
                (output.is_dir() and not any(output.iterdir()))), "Use a fresh output directory")
        output.mkdir(parents=True,exist_ok=True)
        for name,source in files.items():
            dest=output/name
            dest.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(source,dest)
        (output/"index.html").write_text(version+"\n",encoding="ascii")
        (output/".nojekyll").touch()
    return len(files), version


if __name__ == "__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    mode=cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--output",type=Path)
    args=cli.parse_args()
    count,version=build(ROOT,args.output)
    print(f"Digoria {version} · {count} files verified")
