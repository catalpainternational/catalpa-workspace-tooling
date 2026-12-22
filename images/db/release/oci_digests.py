#!/usr/bin/env python3
"""Print the digests inside a buildx OCI archive (docker buildx build --output type=oci,dest=FILE).

  oci_digests.py FILE index      digest of the top image index (image + attestations)
  oci_digests.py FILE image      digest of the platform image manifest (the attestation manifests are skipped)
  oci_digests.py FILE config     digest of that image's config blob (what `docker load` reports as the image ID)

The release workflow compares these with what it finds in the registry after the push, so the pushed image is
shown to be the image the tests ran on.
"""
import json
import sys
import tarfile


def main(path: str, what: str) -> int:
    with tarfile.open(path) as tar:

        def blob(digest: str) -> dict:
            algo, hexd = digest.split(":", 1)
            member = tar.extractfile(f"blobs/{algo}/{hexd}")
            assert member is not None, digest
            return json.load(member)

        top = json.load(tar.extractfile("index.json"))  # type: ignore[arg-type]
        entries = top["manifests"]
        if len(entries) != 1:
            print(f"expected one top-level manifest, found {len(entries)}", file=sys.stderr)
            return 2
        top_desc = entries[0]
        if what == "index":
            print(top_desc["digest"])
            return 0
        top_doc = blob(top_desc["digest"])
        if "manifests" not in top_doc:  # a plain image manifest, no index
            image_digest = top_desc["digest"]
        else:
            images = [
                m
                for m in top_doc["manifests"]
                if "vnd.docker.reference.type" not in (m.get("annotations") or {})
                and (m.get("platform") or {}).get("os") != "unknown"
            ]
            if len(images) != 1:
                print(f"expected one platform image, found {len(images)}", file=sys.stderr)
                return 2
            image_digest = images[0]["digest"]
        if what == "image":
            print(image_digest)
            return 0
        if what == "config":
            print(blob(image_digest)["config"]["digest"])
            return 0
    print(f"unknown selector {what!r}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(__doc__, file=sys.stderr)
        sys.exit(2)
    sys.exit(main(sys.argv[1], sys.argv[2]))
