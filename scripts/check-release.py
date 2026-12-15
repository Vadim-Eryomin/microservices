"""Check the committed source and repeat packaging without reading any working secrets."""

import hashlib
import re
import subprocess
import sys
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]


def verify_docs(tree: Path) -> None:
    for source in tree.rglob("*.md"):
        if not source.is_relative_to(tree / "memory"):
            raise ValueError(f"Outside memory: {source}")
        for link in re.findall(r"\]\(([^ )]+)\)", source.read_text()):
            target = link.split("#", 1)[0]
            if not target or "://" in target:
                continue
            path = (source.parent / target).resolve()
            if not path.is_relative_to(tree) or not path.exists():
                raise ValueError(f"Invalid link in {source.name}: {link}")


def init(tree: Path) -> None:
    cmd = [sys.executable, "scripts/init-env.py"]
    subprocess.run(cmd, cwd=tree, check=True)
    env = tree / ".env"
    digest = hashlib.sha256(env.read_bytes()).digest()
    subprocess.run(cmd, cwd=tree, check=True)
    if (
        env.stat().st_mode & 0o077
        or hashlib.sha256(env.read_bytes()).digest() != digest
    ):
        raise ValueError("Environment changed on restart or has unsafe permissions")


def main() -> None:
    with TemporaryDirectory() as tmp:
        base = Path(tmp)
        tree = base / "microservices"
        tree.mkdir()
        tar = base / "source.tar"
        subprocess.run(["git", "archive", "-o", str(tar), "HEAD"], cwd=ROOT, check=True)
        with tarfile.open(tar) as archive:
            archive.extractall(tree, filter="data")
        verify_docs(tree)
        expected = {
            p.relative_to(base).as_posix(): p for p in tree.rglob("*") if p.is_file()
        }
        if (tree / ".env").exists() or not (tree / ".gitignore").exists():
            raise ValueError("Unsafe or incomplete checkout")
        init(tree)
        cmd = [sys.executable, "scripts/package.py"]
        subprocess.run(cmd, cwd=tree, check=True)
        extracted = base / "extracted"
        with ZipFile(base / "section-source.zip") as package:
            mismatch = set(package.namelist()) ^ set(expected)
            if mismatch:
                raise ValueError(f"Archive differs from Git: {sorted(mismatch)}")
            for name, path in expected.items():
                if package.read(name) != path.read_bytes():
                    raise ValueError(f"Archive changed {name}")
            package.extractall(extracted)
        unpacked = extracted / "microservices"
        init(unpacked)
        subprocess.run(cmd, cwd=unpacked, check=True)
        print(
            f"PASSED Git, links, clean setup, ZIP and repackaging ({len(expected)} files)"
        )


if __name__ == "__main__":
    main()
