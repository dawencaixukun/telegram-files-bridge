#!/usr/bin/env python3
"""CI guard: every `image:` in docker-compose.yml must exist on its registry.

Born from a real incident: compose referenced rqbit/rqbit:9.1.0 (doesn't
exist); the official image is ikatson/rqbit:9.1.0. Pull failures were only
discovered mid-deploy on a NAS behind a proxy. This check runs in CI and
fails fast if an image: tag cannot be resolved.
"""
import re
import subprocess
import sys
from pathlib import Path

COMPOSE = Path(__file__).resolve().parent.parent / "docker-compose.yml"


def image_exists(image: str) -> bool:
    if image.startswith("ghcr.io/"):
        name, tag = image[len("ghcr.io/"):].rsplit(":", 1)
        url = f"https://ghcr.io/v2/{name}/manifests/{tag}"
        # anonymous token flow
        token = subprocess.run(
            ["curl", "-s", f"https://ghcr.io/token?scope=repository:{name}:pull"],
            capture_output=True, text=True, timeout=30).stdout
        import json
        tok = json.loads(token).get("token", "")
        # GHCR 是 OCI 索引（多架构 manifest list）：不带 Accept 头会被判 404
        r = subprocess.run(
            ["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}",
             "-H", f"Authorization: Bearer {tok}",
             "-H", "Accept: application/vnd.oci.image.index.v1+json, "
                   "application/vnd.oci.image.manifest.v1+json, "
                   "application/vnd.docker.distribution.manifest.list.v2+json, "
                   "application/vnd.docker.distribution.manifest.v2+json",
             url],
            capture_output=True, text=True, timeout=30)
        return r.stdout.strip() == "200"
    # docker hub
    name, tag = image.rsplit(":", 1)
    url = f"https://hub.docker.com/v2/repositories/{name}/tags/{tag}"
    r = subprocess.run(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", url],
                       capture_output=True, text=True, timeout=30)
    return r.stdout.strip() == "200"


def main() -> int:
    text = COMPOSE.read_text(encoding="utf-8")
    images = sorted(set(re.findall(r"^\s*image:\s*(\S+)", text, re.M)))
    if not images:
        print("no image: lines found — nothing to verify")
        return 0
    bad = []
    for img in images:
        ok = image_exists(img)
        print(f"{'OK ' if ok else 'FAIL'} {img}")
        if not ok:
            bad.append(img)
    if bad:
        print(f"\n{len(bad)} image tag(s) not resolvable: {', '.join(bad)}")
        return 1
    print("\nall image tags verified")
    return 0


if __name__ == "__main__":
    sys.exit(main())
