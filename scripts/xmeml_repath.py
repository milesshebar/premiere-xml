#!/usr/bin/env python3
"""Rewrite media path prefixes in an xmeml after folders were renamed or moved, then check every path exists.

Each OLD=NEW pair is two absolute path prefixes, matched by whole path components: each <pathurl> is decoded to a
path (any of the file:// forms), and OLD matches only that exact path or a path under it, so /media/shoot never touches
/media/shoot2, /media/shoot's or /media/shoot,old. A rewritten pathurl is written in Premiere's encoding
(`file://localhost` + fcp7_builder.premiere_url_path, XML-escaped). Writes DST (never
edits SRC), prints how many references each file changed, and lists pathurls that don't exist on this machine
afterwards. --text FILE also rewrites the plain and JSON-escaped ('\\/') forms of the prefixes in a sidecar text file
(an EDL json, a clip log csv), in place, first copying it to FILE.pre-repath (FILE.pre-repath-2, -3... if that exists;
a backup is never overwritten); without --do those are counted only. OLD or NEW may be / (re-root every path).
"""
import argparse
import html
import os
import re
import shutil
import sys
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fcp7_builder import pathurl_to_path, premiere_url_path, refuse_overwrite  # noqa: E402


def enc(p):
    return html.escape('file://localhost' + premiere_url_path(p), quote=False)   # as it appears in the XML text


def rewrite(s, forms):
    """Sidecar text: replace every OLD prefix with its NEW in ONE pass (no cascading), longest OLD first, only where OLD
    ends a path component: followed by '/', a JSON-escaped '\\/', a double quote, '<', a line end or the end of the text.
    Quotes, commas, spaces and other punctuation are legal in file names, so they never end a match (a whole path
    followed by one of them, e.g. in a CSV field, is left alone). OLD must also START a path: at a line start, after a
    quote, whitespace, '=' or ',', or right after file:// or file://localhost (plain or JSON-escaped), so /media never
    matches inside /Volumes/x/media. A root OLD ('/') matches an absolute path where one
    starts: at a line start or after a quote, '=', ',' or whitespace. A root NEW drops the doubled separator."""
    table = dict(forms)
    if not table:
        return s, 0
    count = 0
    if any(o in ('/', '\\/') for o in table):
        def root_repl(m):
            nonlocal count
            count += 1
            new = table['\\/' if m.group(2) == '\\/' else '/']
            return m.group(1) + (new if new in ('/', '\\/') else new + m.group(2))
        return re.sub(r'(^|["\'\s=,])(/|\\/)(?=[^/\s"])', root_repl, s, flags=re.M), count
    alt = '|'.join(re.escape(o) for o in sorted(table, key=len, reverse=True))
    left = ('(?:^|(?<=["\'\\s=,])|(?<=file://)|(?<=file://localhost)'   # where a path starts: never mid-path
            '|(?<=file:\\\\/\\\\/)|(?<=file:\\\\/\\\\/localhost))')
    rx = re.compile(f'{left}(?:{alt})(?=/|\\\\/|["<\\r\\n]|$)', re.M)

    def repl(m):
        nonlocal count
        count += 1
        new = table[m.group(0)]
        if new in ('/', '\\/') and s[m.end():m.end() + 1] in ('/', '\\'):
            return ''   # onto root: the separator that follows OLD becomes the leading one
        return new
    return rx.sub(repl, s), count


def unique_backup(path):
    """FILE.pre-repath, or FILE.pre-repath-2, -3, ... when earlier backups exist: an existing backup is never replaced."""
    cand, n = path + '.pre-repath', 2
    while os.path.lexists(cand):
        cand, n = f'{path}.pre-repath-{n}', n + 1
    return cand


def map_path(path, old, new):
    """path re-rooted from directory (or file) OLD to NEW by whole components, or None if OLD doesn't contain it.
    OLD and NEW may be '/' (root); trailing slashes don't matter: ('/', '/archive') maps /media/c.mov to
    /archive/media/c.mov, ('/archive', '/') maps it back."""
    o, n = old.rstrip('/'), new.rstrip('/')
    if path != o and not path.startswith(o + '/'):
        return None
    return (n + path[len(o):]) or '/'


def rewrite_pathurls(s, pairs):
    """XML: decode each <pathurl> to a path, map it by whole path components (OLD itself or OLD + '/...'; longest OLD
    wins; one pass), and write the new path back in Premiere's encoding. Every other byte stays as it was."""
    ordered = sorted(pairs, key=lambda p: len(p[0]), reverse=True)
    count = 0

    def repl(m):
        nonlocal count
        path = pathurl_to_path(m.group(1), xml_escaped=True)
        for old, new in ordered:
            mapped = map_path(path, old, new)
            if mapped is not None:
                count += 1
                return '<pathurl>' + enc(mapped) + '</pathurl>'
        return m.group(0)
    return re.sub(r'<pathurl>([^<]*)</pathurl>', repl, s), count


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('src', help='input xmeml (read only)')
    ap.add_argument('dst', help='output xmeml')
    ap.add_argument('pairs', nargs='+', metavar='OLD=NEW', help='absolute path prefixes')
    ap.add_argument('--text', action='append', default=[], metavar='FILE', help='sidecar text file to rewrite too')
    ap.add_argument('--do', action='store_true', help='actually rewrite the --text files (the XML always goes to DST)')
    a = ap.parse_args()
    refuse_overwrite([a.src, *a.text], [a.dst])   # DST may be neither the input XML nor a sidecar
    pairs = [p.split('=', 1) for p in a.pairs]
    if any(len(p) != 2 for p in pairs):
        sys.exit('each pair must be OLD=NEW')
    pairs = [(o.rstrip('/') or '/', n.rstrip('/') or '/') for o, n in pairs]   # prefixes are directories or files
    if any(not o.startswith('/') or not n.startswith('/') for o, n in pairs):
        sys.exit('OLD and NEW must be absolute paths')
    if any(o == '/' for o, _ in pairs) and len(pairs) > 1:
        sys.exit('a root mapping (/=NEW) re-roots every path: give it on its own')

    # Read everything first: a missing or unreadable file stops the run before anything is written.
    try:
        xml_text = open(a.src, encoding='utf-8', newline='').read()
        texts = {path: open(path, encoding='utf-8', newline='').read() for path in a.text}
    except OSError as e:
        sys.exit(f'cannot read {e.filename}: {e.strerror}; nothing was changed')
    forms = [f for old, new in pairs   # plain and JSON-escaped forms
             for f in ((old, new), (old.replace('/', '\\/'), new.replace('/', '\\/')))]
    total = 0
    rewritten = {}
    for path, s in texts.items():
        s, n = rewrite(s, forms)
        total += n
        print(f'{n:5d} references  {path}')
        rewritten[path] = (s, n)
    s, n = rewrite_pathurls(xml_text, pairs)
    total += n
    print(f'{n:5d} references  {a.src} -> {a.dst}')
    with open(a.dst, 'w', encoding='utf-8', newline='') as fh:
        fh.write(s)
    for path, (s, n) in rewritten.items():
        if a.do and n:
            backup = unique_backup(path)
            with open(path, 'rb') as fin, open(backup, 'xb') as fout:   # 'x': never overwrite an existing backup
                shutil.copyfileobj(fin, fout)
            shutil.copystat(path, backup)
            print(f'      backup  {backup}')
            with open(path, 'w', encoding='utf-8', newline='') as fh:
                fh.write(s)
    miss = [pathurl_to_path(f.findtext('pathurl')) for f in ET.parse(a.dst).getroot().iter('file')
            if f.find('pathurl') is not None and not os.path.exists(pathurl_to_path(f.findtext('pathurl')))]
    print(f'{total} references rewritten{"" if a.do or not a.text else " (text files: dry run)"}; '
          f'XML files missing on disk now: {len(miss)}')
    for m in miss[:20]:
        print('  missing', m)


if __name__ == '__main__':
    main()
