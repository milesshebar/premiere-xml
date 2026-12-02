#!/usr/bin/env python3
"""Pre-delivery sanity check of an xmeml (Premiere or Resolve), no NLE needed.

Reports:
  - <file> definitions (a <file id> with a <pathurl>) and how many point at paths missing on this machine;
  - clipitems whose <in> is negative or whose <out> runs past the clipitem's own <duration> (the file length in the
    clipitem's rate, which is the sequence rate for mixed-rate clips);
  - <file id>s defined in full more than once (Premiere refuses or silently drops such XMLs; its own exports never
    do it; see references/import-verify.md).
Exit status 1 if any of the three is non-empty.
"""
import argparse
import collections
import os
import sys
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fcp7_builder import pathurl_to_path  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("xml", help="xmeml file to check")
    ap.add_argument("--strip-prefix", default="", help="shorten printed missing paths by dropping everything up to "
                    "and including this string (e.g. 'Dropbox/')")
    a = ap.parse_args()

    r = ET.parse(a.xml).getroot()
    files, defs = {}, collections.Counter()
    for f in r.iter("file"):
        if f.get("id") and f.find("pathurl") is not None:
            defs[f.get("id")] += 1
            dur = f.find("duration")
            files[f.get("id")] = (pathurl_to_path(f.find("pathurl").text), int(dur.text) if dur is not None else None)
    miss = [p for p, _ in files.values() if not os.path.exists(p)]
    bad = [(ci.findtext("name"), ci.findtext("in"), ci.findtext("out"), ci.findtext("duration"))
           for ci in r.iter("clipitem")
           if ci.findtext("duration") and (int(ci.findtext("out")) > int(ci.findtext("duration"))
                                           or int(ci.findtext("in")) < 0)]
    dup = {k: v for k, v in defs.items() if v > 1}
    print(f"files {len(files)} | missing locally {len(miss)} | clipitems {sum(1 for _ in r.iter('clipitem'))} "
          f"| out of range {len(bad)}")
    for b in bad:
        print("  OUT OF RANGE", b)
    for m in miss:
        print("  missing", m.split(a.strip_prefix)[-1] if a.strip_prefix else m)
    print(f"duplicate full <file> definitions: {len(dup)}" + (" " + ", ".join(list(dup)[:10]) + (" ..." if len(dup) > 10 else "")
                                                              if dup else ""))
    return 1 if (miss or bad or dup) else 0


if __name__ == "__main__":
    sys.exit(main())
