#!/usr/bin/env python3
"""Print and verify the OS/architecture of every image inside a `docker save` archive.

    offline/check-archive-arch.py images/mamba-images.tar.gz [linux/amd64]

Works for both archive layouts (classic manifest.json and OCI index.json), so it
tells the truth even where `docker image inspect` shows the host's variant.
Exit 1 if any image (or any platform in a multi-platform index) is not the target.
"""

import gzip
import json
import sys
import tarfile


def main() -> int:
    path, want = sys.argv[1], (sys.argv[2] if len(sys.argv) > 2 else "linux/amd64")
    opener = gzip.open if path.endswith(".gz") else open
    with opener(path, "rb") as fh, tarfile.open(fileobj=fh, mode="r|") as tar:
        blobs: dict[str, bytes] = {}
        for m in tar:  # stream once; keep only small JSON files
            if m.isfile() and m.size < 4 * 1024 * 1024:
                f = tar.extractfile(m)
                if f:
                    blobs[m.name] = f.read()

    def blob(digest: str) -> dict:
        algo, h = digest.split(":", 1)
        return json.loads(blobs[f"blobs/{algo}/{h}"])

    results: list[tuple[str, str]] = []
    if "manifest.json" in blobs:
        for entry in json.loads(blobs["manifest.json"]):
            cfg = json.loads(blobs[entry["Config"]])
            for tag in entry.get("RepoTags") or ["<untagged>"]:
                results.append((tag, f"{cfg.get('os')}/{cfg.get('architecture')}"))
    elif "index.json" in blobs:
        def walk(desc: dict, name: str):
            mt = desc.get("mediaType", "")
            if "index" in mt or "manifest.list" in mt:
                for d in blob(desc["digest"]).get("manifests", []):
                    walk(d, name)
            else:
                cfg = blob(blob(desc["digest"])["config"]["digest"])
                results.append((name, f"{cfg.get('os')}/{cfg.get('architecture')}"))
        for d in json.loads(blobs["index.json"]).get("manifests", []):
            walk(d, d.get("annotations", {}).get("io.containerd.image.name", d["digest"][:19]))
    else:
        print("not a docker save archive", file=sys.stderr)
        return 2

    bad = False
    for name, plat in results:
        ok = plat == want or plat == "unknown/unknown"  # attestation manifests
        bad |= not ok
        print(f"  {'OK ' if ok else 'BAD'} {name:<50} {plat}")
    if bad:
        print(f"ERROR: archive contains images that are not {want}. Rebuild/re-pull for {want}.", file=sys.stderr)
        return 1
    print(f"all images are {want}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
