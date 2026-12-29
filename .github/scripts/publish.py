"""Checks and publishes the release in incoming/, for the branch incoming/vX.Y.Z.

    publish.py check BRANCH      the files are the ones of a release, whole and signed
    publish.py publish BRANCH    draft, upload, compare, and only then publish
    publish.py changelog BRANCH  add its notes to CHANGELOG.md on main

A version that is published is never changed: the same files again are left as
they are, other files are refused.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

REPO = "lz-freedom/xiangzhi-releases"
APP = "app.xiangzhi.mac"
# The public half of the key that signs updates, as the app has it.
UPDATE_KEY = "HsujgX1ASv/7sjKGsq3n1KFhyizcjBkgljHb31B7xgk="
FILES = Path("incoming")
NOTES = "notes.md"
# A rehearsal is of a test app and signed with a key of its own, which no
# released app accepts. It is a prerelease, which no app is offered.
REHEARSAL = re.compile(r"0\.0\.0-rehearsal\.\d+")
REHEARSAL_KEY = "rehearsal-key.pub"
REHEARSAL_APP = "app.xiangzhi.updatetest"


def need(ok, message):
    if not ok:
        raise SystemExit("publish: " + message)


def version_of(branch):
    m = re.fullmatch(r"incoming/v(\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?)", branch)
    need(m, f"{branch} names no version")
    return m[1]


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def assets(version):
    return sorted(p for p in FILES.iterdir() if p.name not in (NOTES, REHEARSAL_KEY))


def verify(key, statement, signature):
    """Checks an Ed25519 signature, all three in the forms mygo writes."""
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        der = bytes.fromhex("302a300506032b6570032100") + base64.b64decode(key, validate=True)
        (d / "key.der").write_bytes(der)
        (d / "message").write_bytes(statement)
        (d / "signature").write_bytes(base64.b64decode(signature, validate=True))
        p = subprocess.run(["openssl", "pkeyutl", "-verify", "-pubin", "-keyform", "DER", "-inkey", d / "key.der", "-rawin",
                            "-in", d / "message", "-sigfile", d / "signature"], capture_output=True, text=True)
        return p.returncode == 0


def check(version):
    need(FILES.is_dir(), "no incoming/")
    v = re.escape(version)
    names = {p.name for p in FILES.iterdir()}
    wanted = {f"xiang-zhi-{version}-arm64.dmg", f"xiang-zhi-{version}-darwin-arm64.tar.gz",
              "update-darwin-arm64.json", "install.sh", "SHA256SUMS", NOTES}
    delta = re.compile(rf"xiang-zhi-[0-9A-Za-z.-]+-to-{v}-darwin-arm64\.delta")
    key, app = UPDATE_KEY, APP
    if REHEARSAL.fullmatch(version):
        wanted.add(REHEARSAL_KEY)
        need(REHEARSAL_KEY in names, "a rehearsal without its key")
        key = (FILES / REHEARSAL_KEY).read_text().strip()
        app = REHEARSAL_APP
        need(key != UPDATE_KEY, "a rehearsal signed with the release key")
    need(all((FILES / n).is_file() and not (FILES / n).is_symlink() for n in names), "something that is not a file")
    need(not wanted - names, f"missing {sorted(wanted - names)}")
    extra = {n for n in names - wanted if not delta.fullmatch(n)}
    need(not extra, f"unexpected files {sorted(extra)}")

    sums = {}
    for line in (FILES / "SHA256SUMS").read_text().splitlines():
        digest, _, name = line.partition("  ")
        sums[name] = digest
    listed = {n for n in names if n.endswith((".dmg", ".tar.gz", ".delta"))} | {"install.sh"}
    need(set(sums) == listed, f"SHA256SUMS lists {sorted(sums)}")
    for name, digest in sums.items():
        need(sha256(FILES / name) == digest, f"{name} is not the file SHA256SUMS lists")

    manifest = json.loads((FILES / "update-darwin-arm64.json").read_text())
    need(manifest.get("version") == version, f"the manifest is of {manifest.get('version')}")
    here = f"https://github.com/{REPO}/releases/download/"
    signed = [("archive", "", manifest)] + [("delta", d["from"], d) for d in manifest.get("deltas", [])]
    seen = set()
    for kind, base, f in signed:
        need(f["url"].startswith(f"{here}v{version}/"), f"the manifest names {f['url']}")
        name = f["url"].rsplit("/", 1)[1]
        need(name in names and name not in seen, f"the manifest names {name}")
        seen.add(name)
        need((FILES / name).stat().st_size == f["size"], f"{name} has another size than the manifest says")
        statement = (f"mygo-update-file-2\napp {app}\nkind {kind}\ntarget darwin-arm64\nversion {version}\n"
                     f"from {base}\nsha256 {sha256(FILES / name)}\n").encode()
        need(verify(key, statement, f["signature2"]), f"{name} is not signed with the update key")
    need(seen == {n for n in names if n.endswith((".tar.gz", ".delta"))}, "files the manifest does not name")
    for old in manifest.get("previous", []):
        need(old["url"].startswith(here), f"the manifest names {old['url']}")

    script = (FILES / "install.sh").read_text()
    need(f"https://github.com/{REPO}/releases/latest/download/" in script, "install.sh downloads from elsewhere")
    for name in ("install.sh", "update-darwin-arm64.json", NOTES):
        text = (FILES / name).read_text()
        for address in re.findall(r"github\.com/[\w.-]+/[\w.-]+", text):
            need(address in (f"github.com/{REPO}", "github.com/egoist/mygo"), f"{name} names {address}")
        need(not re.search(r"/Users/|/home/", text), f"{name} names a folder of a computer")
    print(f"{version}: {len(names)} files are whole and signed")


def gh(*args, check=True):
    p = subprocess.run(["gh", *map(str, args)], capture_output=True, text=True)
    need(p.returncode == 0 or not check, f"gh {' '.join(map(str, args[:3]))}: {p.stderr.strip()}")
    return p


def release(version):
    """The release of version, a draft too, or None."""
    p = gh("release", "view", f"v{version}", "--repo", REPO, "--json", "isDraft,assets", check=False)
    if p.returncode != 0:
        need("not found" in p.stderr, p.stderr.strip())
        return None
    return json.loads(p.stdout)


def same(found, version):
    """Whether the release has exactly the files of incoming/."""
    have = {a["name"]: a["digest"] for a in found["assets"] if a["state"] == "uploaded"}
    return have == {p.name: "sha256:" + sha256(p) for p in assets(version)}


def order(version):
    return tuple(map(int, version.split("-")[0].split(".")))


def publish(version):
    tag, prerelease = f"v{version}", "-" in version
    found = release(version)
    if found and not found["isDraft"]:
        need(same(found, version), f"{tag} is published with other files: give the new ones a new version")
        print(f"{tag} is published already")
        return
    if found:  # what a run that failed left
        gh("release", "delete", tag, "--repo", REPO, "--yes")
    gh("release", "create", tag, "--repo", REPO, "--draft", "--target", "main", "--title", f"响指 {version}", "--notes-file", FILES / NOTES)
    gh("release", "upload", tag, "--repo", REPO, *assets(version))
    need(same(release(version), version), "the files uploaded are not the files checked")
    how = ["--prerelease", "--latest=false"]
    if not prerelease:
        latest = gh("api", f"repos/{REPO}/releases/latest", "--jq", ".tag_name", check=False)
        need(latest.returncode == 0 or "Not Found" in latest.stderr, latest.stderr.strip())
        newest = latest.returncode != 0 or order(version) > order(latest.stdout.strip()[1:])
        how = ["--latest" if newest else "--latest=false"]
    gh("release", "edit", tag, "--repo", REPO, "--draft=false", *how)
    print(f"published {tag} {' '.join(how)}")


def with_notes(log, version, notes):
    """The change log with the section of version, newest first."""
    if f"\n## {version}\n" in log:
        return log
    head, *rest = re.split(r"(?m)^(?=## )", log)
    section = f"## {version}\n\n{notes.strip()}\n\n"
    at = next((i for i, s in enumerate(rest) if order(s.split()[1]) < order(version)), len(rest))
    rest = [s.rstrip() + "\n\n" for s in rest]
    rest.insert(at, section)
    return (head.rstrip() + "\n\n" + "".join(rest)).rstrip() + "\n"


def changelog(version):
    if "-" in version:
        return
    notes = (FILES / NOTES).read_text()

    def git(*args):
        subprocess.run(["git", *args], check=True)
    git("fetch", "--depth=1", "origin", "main")
    git("switch", "--detach", "FETCH_HEAD")
    path = Path("CHANGELOG.md")
    log = path.read_text()
    new = with_notes(log, version, notes)
    if new == log:
        return
    path.write_text(new)
    git("config", "user.name", "github-actions[bot]")
    git("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
    git("commit", "-m", f"更新记录：{version}", "--", "CHANGELOG.md")
    git("push", "origin", "HEAD:main")


if __name__ == "__main__":
    os.chdir(os.environ.get("GITHUB_WORKSPACE", "."))
    {"check": check, "publish": publish, "changelog": changelog}[sys.argv[1]](version_of(sys.argv[2]))
