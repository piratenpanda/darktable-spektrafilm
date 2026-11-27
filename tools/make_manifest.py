#!/usr/bin/env python3
"""Build manifest.json for a spektrafilm data repository.

The manifest is what darktable's spektrafilm module reads to find out which
spectral data packs exist and what each one's files should hash to. It is
generated from the packs themselves rather than written by hand, because the
module refuses to install any file whose sha256 does not match -- a manifest
edited by hand drifts from the pack the moment either changes, and the failure
shows up as "a downloaded file failed its checksum" with no hint why.

Layout it expects and produces:

    <repo>/manifest.json
    <repo>/packs/<name>/pack.json
    <repo>/packs/<name>/spectra_lut.f32
    <repo>/packs/<name>/profiles/*.json

A pack_format 3 pack carries more than one spectral upsampling table and names
them in pack.json's "spectral_upsampling" array, one object per table:

    {"identifier": "hanatos2025",       "kind": "irradiance",
     "file": "spectra_lut.f32", "default": true}
    {"identifier": "arctic2026beta04",  "kind": "reflectance",
     "file": "spectra_lut_arctic2026beta04.f32", "scene_illuminant": "D65"}

The fields mirror the .toml sidecars upstream ships beside each .npy, which is
where the data comes from. A reflectance table must name the scene illuminant
it was recovered under, because the runtime has to project chromaticity under
that same white; an irradiance table projects under the film's own reference
illuminant and so names nothing.

Usage:

    ./make_manifest.py /path/to/repo                 # every pack under packs/
    ./make_manifest.py /path/to/repo --default 0.3.3 # pick the default pack

The pack a fresh edit gets is the one flagged "default". Every other pack is
only ever fetched when an edit explicitly asks for it, by its pack_hash or by
the lut_hash of one of its tables.

Being listed here is also what PUBLISHES a pack. darktable records the
identity of every entry it reads -- the pack_hash, or the default table's
lut_hash for a pack that declares none -- and from then on uses a downloaded
pack only if its identity is on that list or default_pack names it; the
built-in looks are only offered on a published pack. It reads that identity
back from the installed pack.json, so the pack_hash published here has to be
the one pack.json carries AND the one its contents hash to (see
check_pack_hash). The list is never cleared, so dropping an entry does not
unpublish it for anyone who has seen it, but nobody new can fetch it.
"""

import argparse
import hashlib
import json
import os
import re
import struct
import sys

# Mirrors _parse_manifest() in src/common/spektra_fetch.c. Kept in sync by hand;
# if the C side gets stricter, tighten these too or the repository will publish
# manifests that darktable rejects at the last moment.
MAX_FILES = 512
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_TOTAL_BYTES = 256 * 1024 * 1024
RELPATH_RE = re.compile(r"^[A-Za-z0-9._/-]+$")
# SF_PACK_FORMAT_MIN / SF_PACK_FORMAT_MAX in src/common/spektra_sim.h. The
# module skips an entry outside these, so publishing one only hides it.
PACK_FORMAT_MIN = 2
PACK_FORMAT_MAX = 3
# SF_MAX_TABLES, and the identifier / lut_id buffers of sf_table_t, in
# src/common/spektra_sim.[ch]. The loader stops reading tables at the cap
# without saying so, and refuses a header id that does not fit.
MAX_TABLES = 8
MAX_IDENTIFIER = 63
MAX_LUT_ID = 255
HASH_RE = re.compile(r"^[0-9a-f]{8}$")


def valid_relpath(p):
    """The module's _valid_relpath(): every path here becomes a file darktable
    creates, so anything that could escape the destination directory is
    rejected outright rather than rewritten into something safe."""
    if not p or len(p) > 255:
        return False
    if p[0] in "./\\":
        return False
    if ".." in p or "\\" in p or ":" in p:
        return False
    if p.count("/") > 1:  # one optional subdirectory (profiles/), nothing deeper
        return False
    return bool(RELPATH_RE.match(p))


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read_lut_header(path):
    """Pull identity out of spectra_lut.f32.

    Header is fixed-width up to the id string: magic "SFS2", int32 header
    version, int32 dims[3], int32 dtype, uint32 lut_hash, int32 id_len, then
    id_len bytes. The hash is the pack's real identity -- the version string in
    pack.json is not, since an editable dev install reports whatever
    pyproject.toml happens to say."""
    with open(path, "rb") as f:
        magic = f.read(4)
        if magic != b"SFS2":
            raise ValueError(f"{path}: not a spektrafilm spectral LUT")
        (hdr_version,) = struct.unpack("<i", f.read(4))
        if hdr_version != 2:
            raise ValueError(f"{path}: LUT header version {hdr_version}, expected 2")
        dims = struct.unpack("<3i", f.read(12))
        (dtype,) = struct.unpack("<i", f.read(4))
        (lut_hash,) = struct.unpack("<I", f.read(4))
        (id_len,) = struct.unpack("<i", f.read(4))
        if not 0 <= id_len <= MAX_LUT_ID:
            raise ValueError(f"{path}: header id is {id_len} bytes, the module "
                             f"reads at most {MAX_LUT_ID}")
        lut_id = f.read(id_len).decode("utf-8")

    if dtype not in (0, 1):
        raise ValueError(f"{path}: dtype {dtype}, the module reads 0 (float32) "
                         f"or 1 (float16)")
    # 0 is what every reader takes for "no table", so an edit could never ask
    # for this one
    if not lut_hash:
        raise ValueError(f"{path}: table hash is 0")

    # Catch a truncated LUT here rather than after it has been published: the
    # module's cheap header peek would happily accept it, so a short file only
    # surfaces as a wrong render.
    elem = 4 if dtype == 0 else 2
    expected = dims[0] * dims[1] * dims[2] * elem + 32 + id_len
    actual = os.path.getsize(path)
    if expected != actual:
        raise ValueError(
            f"{path}: expected {expected} bytes from its header, found {actual}"
        )

    return lut_hash, lut_id


def read_tables(packdir, meta_json, pack_format):
    """The pack's spectral upsampling tables, in publication order.

    Below format 3 a pack carries exactly one, unnamed in pack.json and implied
    by the file: it is the irradiance table, and its identity is whatever its
    own header says. Declaring that implicit table explicitly here is what lets
    everything downstream treat both formats alike.
    """
    if pack_format < 3:
        return [{"identifier": "", "kind": "irradiance",
                 "file": "spectra_lut.f32", "default": True}]

    decl = meta_json.get("spectral_upsampling")
    if not isinstance(decl, list) or not decl:
        raise ValueError(f"{packdir}: pack_format {pack_format} declares no "
                         f"spectral_upsampling tables")

    tables, seen_id, seen_file = [], set(), set()
    for t in decl:
        if not isinstance(t, dict):
            raise ValueError(f"{packdir}: spectral_upsampling entry is not an object")
        ident = t.get("identifier", "")
        kind = t.get("kind", "")
        fname = t.get("file", "")
        if not ident:
            raise ValueError(f"{packdir}: spectral_upsampling entry has no identifier")
        if len(ident) > MAX_IDENTIFIER:
            raise ValueError(f"{packdir}: table identifier {ident!r} is longer "
                             f"than the module's {MAX_IDENTIFIER} characters")
        if kind not in ("irradiance", "reflectance"):
            raise ValueError(f"{packdir}: table {ident!r} has kind {kind!r}, "
                             f"expected 'irradiance' or 'reflectance'")
        if not fname or not valid_relpath(fname) or "/" in fname:
            raise ValueError(f"{packdir}: table {ident!r} names file {fname!r}, "
                             f"which is not a plain file name the module accepts")
        # A reflectance table is recovered under a scene illuminant and the
        # runtime must project chromaticity under that same white; without it
        # the table renders with the wrong input adaptation and nothing says so.
        if kind == "reflectance" and not t.get("scene_illuminant"):
            raise ValueError(f"{packdir}: reflectance table {ident!r} names no "
                             f"scene_illuminant")
        if kind == "irradiance" and t.get("scene_illuminant"):
            raise ValueError(f"{packdir}: irradiance table {ident!r} names a "
                             f"scene_illuminant, which it projects under the "
                             f"film's reference illuminant instead")
        if ident in seen_id:
            raise ValueError(f"{packdir}: two tables both identify as {ident!r}")
        if fname in seen_file:
            raise ValueError(f"{packdir}: two tables both name file {fname!r}")
        seen_id.add(ident)
        seen_file.add(fname)
        tables.append(t)

    if len(tables) > MAX_TABLES:
        raise ValueError(f"{packdir}: {len(tables)} tables, the module reads only "
                         f"the first {MAX_TABLES}")

    defaults = [t for t in tables if t.get("default")]
    if len(defaults) != 1:
        raise ValueError(f"{packdir}: {len(defaults)} tables flagged default, "
                         f"expected exactly one -- it is what a fresh edit gets")
    return tables


def _fnv1a(data):
    """The exporter's hash (spektrafilm_export_data.py), for check_pack_hash."""
    h = 2166136261
    for b in data:
        h = ((h ^ b) * 16777619) & 0xFFFFFFFF
    return h


def check_pack_hash(packdir, meta, meta_json, profiles):
    """pack.json's pack_hash, lowercased, after checking it is still the hash of
    the pack's contents. None for a pack that declares none.

    pack_hash is the pack's identity to darktable: the edits that name it, the
    directory a download lands in and, since darktable#23253, the published
    list. A file edited in place after export -- a profile fixed by hand, a
    constant corrected in pack.json -- leaves the old hash standing over new
    contents, and darktable then cannot tell the revised pack from the one
    users already have: an installed copy is never refetched, and an edit
    recording that hash renders differently depending on which copy a machine
    holds. Recomputed here exactly as spektrafilm_export_data.py computes it,
    which its comment promises is possible from the directory alone."""
    ph = meta_json.get("pack_hash")
    if ph is None:
        return None
    if not isinstance(ph, str) or not HASH_RE.match(ph.lower()) or int(ph, 16) == 0:
        raise ValueError(f"{meta}: pack_hash {ph!r} is not 8 nonzero hex digits")

    ident = ["pack_format=%d" % meta_json["pack_format"],
             "spektrafilm_version=%s" % meta_json.get("spektrafilm_version", ""),
             "constants=" + json.dumps(
                 {k: v for k, v in meta_json.items()
                  if k not in ("spectral_upsampling", "pack_hash")},
                 sort_keys=True, separators=(",", ":"))]
    for t in meta_json.get("spectral_upsampling") or []:
        ident.append("table=%s:%s:%s" % (t["identifier"], t["kind"], t["file"]))
    for rel in profiles:
        with open(os.path.join(packdir, rel), "rb") as f:
            ident.append("profile=%s:%08x" % (os.path.basename(rel), _fnv1a(f.read())))
    got = "%08x" % _fnv1a("\n".join(ident).encode())
    if got != ph.lower():
        raise ValueError(
            f"{meta}: pack_hash {ph} but the pack's contents hash to {got} -- a "
            f"file was changed after export. Re-export the pack (it then becomes "
            f"a new pack), or restore the files that were edited")
    return ph.lower()


def build_pack_entry(repo, packdir, make_default):
    rel_base = os.path.relpath(packdir, repo).replace(os.sep, "/")
    if not valid_relpath(rel_base):
        raise ValueError(f"{rel_base}: pack directory name the module would reject")

    meta = os.path.join(packdir, "pack.json")
    if not os.path.isfile(meta):
        raise ValueError(f"{packdir}: missing pack.json")
    meta_json = json.load(open(meta))

    # Republish pack.json's container format so darktable can tell, from the
    # manifest alone, whether it could load this pack -- without that it only
    # finds out after downloading the whole thing and failing to parse it.
    # Required, not defaulted: darktable refuses a pack that declares no
    # format, so publishing one would only move the failure to the user.
    if "pack_format" not in meta_json:
        raise ValueError(f"{meta}: no pack_format, re-export this pack")
    pack_format = int(meta_json["pack_format"])
    if not PACK_FORMAT_MIN <= pack_format <= PACK_FORMAT_MAX:
        raise ValueError(f"{meta}: pack_format {pack_format}, darktable reads "
                         f"{PACK_FORMAT_MIN}..{PACK_FORMAT_MAX} -- move these "
                         f"bounds only together with SF_PACK_FORMAT_MAX")

    decl = read_tables(packdir, meta_json, pack_format)

    tables, default_table = [], None
    for t in decl:
        full = os.path.join(packdir, t["file"])
        if not os.path.isfile(full):
            raise ValueError(f"{packdir}: table {t['identifier'] or 'spectra_lut'!r} "
                             f"names missing file {t['file']}")
        # Identity comes from the table's own header, never from pack.json:
        # a declaration can be hand-edited onto the wrong file, and the hash is
        # what every edit records and every download is matched against.
        lut_hash, lut_id = read_lut_header(full)
        # The header id names the kind, not the method ("irradiance_xy_tc@0.3.3"
        # for hanatos2025), so the declaration's identifier cannot be checked
        # against it -- but its kind can, and confusing the two is the one
        # mistake here that renders plausibly instead of failing: the runtime
        # would relight a table that is already irradiance, or project an
        # unrelit reflectance under the wrong white. Only a positive
        # contradiction is an error; a header naming neither is accepted, since
        # the convention is the exporter's and may reasonably grow.
        other = "reflectance" if t["kind"] == "irradiance" else "irradiance"
        if other in lut_id and t["kind"] not in lut_id:
            raise ValueError(f"{packdir}: table {t['identifier']!r} is declared "
                             f"{t['kind']} but its header says {lut_id!r}")
        row = {
            "identifier": t["identifier"] or lut_id,
            "kind": t["kind"],
            "lut_id": lut_id,
            "lut_hash": "%08x" % lut_hash,
            "file": t["file"],
        }
        if t["kind"] == "reflectance":
            row["scene_illuminant"] = t["scene_illuminant"]
        # an edit records a table by hash, so one pack cannot carry two
        # tables that hash alike -- whichever came first would always win
        for prev in tables:
            if prev["lut_hash"] == row["lut_hash"]:
                raise ValueError(f"{packdir}: tables {prev['identifier']!r} and "
                                 f"{row['identifier']!r} both hash to {row['lut_hash']}")
        tables.append(row)
        if t.get("default"):
            default_table = row

    # darktable will not use a directory without profiles/ as a pack at all
    # (_peek_lut() in spektra_fetch.c): it is a table with no film to apply it
    # to, which is also what a half-finished download looks like
    profdir = os.path.join(packdir, "profiles")
    profiles = (sorted("profiles/" + n for n in os.listdir(profdir)
                       if n.endswith(".json"))
                if os.path.isdir(profdir) else [])
    if not profiles:
        raise ValueError(f"{packdir}: no profiles/*.json, darktable would not "
                         f"use this pack")
    pack_hash = check_pack_hash(packdir, meta, meta_json, profiles)

    paths = ["pack.json"] + [t["file"] for t in tables] + profiles

    files, total = [], 0
    for rel in paths:
        if not valid_relpath(rel):
            raise ValueError(f"{rel}: path the module would reject")
        full = os.path.join(packdir, rel)
        size = os.path.getsize(full)
        if size == 0 or size > MAX_FILE_BYTES:
            raise ValueError(f"{rel}: size {size} outside what the module accepts")
        total += size
        files.append({"path": rel, "size": size, "sha256": sha256(full)})

    if len(files) > MAX_FILES:
        raise ValueError(f"{rel_base}: {len(files)} files, module caps at {MAX_FILES}")
    if total > MAX_TOTAL_BYTES:
        raise ValueError(f"{rel_base}: {total} bytes, module caps at {MAX_TOTAL_BYTES}")

    # lut_id / lut_hash stay the DEFAULT table's, unchanged in meaning and
    # position, so a reader that predates multi-table packs still parses every
    # entry it meets. It will refuse a format 3 pack on pack_format alone --
    # which is the point of bumping it, since such a reader would otherwise
    # load spectra_lut.f32, ignore the rest, and report a table match an edit
    # made against another of them never had.
    # Identity of the pack, not of its table: a release can carry a table
    # forward byte-identical while its profiles move, and then two packs share
    # one lut_hash and render differently. Republished from pack.json so the
    # module can match an edit to the pack it was developed against without
    # downloading candidates to compare them.
    entry = {
        "lut_id": default_table["lut_id"],
        "lut_hash": default_table["lut_hash"],
        **({"pack_hash": pack_hash} if pack_hash else {}),
        "pack_format": pack_format,
        "spektrafilm_version": meta_json.get("spektrafilm_version", ""),
        "base": rel_base,
        "files": files,
    }
    # Additive: one row per table, the default first. Absent below format 3,
    # where the single table is fully described by the two fields above.
    if pack_format >= 3:
        entry["tables"] = ([default_table]
                           + [t for t in tables if t is not default_table])
    if make_default:
        entry["default"] = True
    return entry, total


def looks_like_packs_dir(path):
    """True when path directly contains pack directories rather than being the
    repository root. Checked by content, not by name, so a renamed or
    symlinked checkout still resolves."""
    if not os.path.isdir(path):
        return False
    for n in os.listdir(path):
        if os.path.isfile(os.path.join(path, n, "pack.json")):
            return True
    return False


def find_packs_dir(given):
    """Work out where the packs live.

    Accepts the repository root, the packs directory itself, or a single pack
    directory, because all three are things you would plausibly type and only
    one of them used to work. Returns (repo_root, packs_dir) or raises with an
    error that says which paths were actually examined -- the previous version
    reported only "<path>/packs: not a directory", which is the one piece of
    information that does not help you find the mistake.
    """
    given = os.path.abspath(os.path.expanduser(given))

    if not os.path.isdir(given):
        raise SystemExit(f"{given}: not a directory (does this path exist?)")

    # the repository root: packs/ underneath it
    candidate = os.path.join(given, "packs")
    if looks_like_packs_dir(candidate):
        return given, candidate

    # pointed straight at packs/
    if looks_like_packs_dir(given):
        return os.path.dirname(given), given

    # pointed at one pack; step up twice
    if os.path.isfile(os.path.join(given, "pack.json")):
        packs = os.path.dirname(given)
        return os.path.dirname(packs), packs

    found = sorted(os.listdir(given))[:8]
    raise SystemExit(
        f"no packs found from {given}\n"
        f"  looked for   {candidate}{os.sep}<name>{os.sep}pack.json\n"
        f"  and for      {given}{os.sep}<name>{os.sep}pack.json\n"
        f"  {given} contains: {', '.join(found) if found else '(empty)'}\n"
        f"\nPass the repository root, e.g.  {sys.argv[0]} /path/to/"
        f"darktable-spektrafilm\n"
        f"Expected layout: <repo>/packs/<version>/pack.json"
    )


def compare_with_previous(out, published, default_name):
    """Say what regenerating changes that is easy to change by accident: a
    published pack dropping out, and the default moving -- which is what every
    fresh edit everywhere gets, and which --default has to be passed again on
    every run to keep."""
    try:
        with open(out) as f:
            old = json.load(f).get("packs", [])
    except (OSError, ValueError):
        return
    for p in old:
        ident = p.get("pack_hash") or p.get("lut_hash")
        if ident and ident not in published:
            print(f"warning: {p.get('base', '?')} ({ident}) was published and is no "
                  f"longer listed -- nobody new can fetch it, so edits that "
                  f"recorded it stop being reproducible on a fresh install")
    was = [p.get("base", "?") for p in old if p.get("default")]
    now = "packs/" + default_name
    if was and was[0] != now:
        print(f"note: the default pack changes from {was[0]} to {now}; pass "
              f"--default {os.path.basename(was[0])} to keep it")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "repo",
        nargs="?",
        default=None,
        help="root of the data repository (default: the repository this script "
        "lives in, so running it from tools/ with no argument works)",
    )
    ap.add_argument(
        "--default",
        help="name of the pack directory under packs/ to flag as default "
        "(defaults to the last one in sorted order)",
    )
    ap.add_argument("-o", "--output", help="where to write (default <repo>/manifest.json)")
    args = ap.parse_args()

    # With no argument, assume this script sits at <repo>/tools/, which is where
    # the README puts it. Running it from inside tools/ was the easiest way to
    # trip the old error.
    given = args.repo or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    repo, packsdir = find_packs_dir(given)
    print(f"repository {repo}")

    # Oldest first, and numerically -- "0.3.10" is newer than "0.3.9" and sorts
    # before it as text. The order is load-bearing, not cosmetic: the module
    # takes the FIRST manifest entry carrying the table an edit asks for, and
    # once a release leaves the spectral table unchanged, several packs carry
    # it. An edit recording no pack_hash predates pack identity, so the oldest
    # pack holding its table is the one it was made with; emitting newest first
    # would silently hand every such edit the newest profiles instead.
    #
    # --default is independent of this and still decides what a fresh edit gets.
    names = sorted(
        (n for n in os.listdir(packsdir) if os.path.isdir(os.path.join(packsdir, n))),
        key=lambda n: [int(x) if x.isdigit() else x
                       for x in re.split(r"(\d+)", n)],
    )
    if not names:
        sys.exit(f"{packsdir}: no packs found")

    default_name = args.default or names[-1]
    if default_name not in names:
        sys.exit(f"--default {default_name}: no such pack (have: {', '.join(names)})")

    packs, seen, published = [], {}, {}
    for name in names:
        entry, total = build_pack_entry(
            repo, os.path.join(packsdir, name), name == default_name
        )
        # Two packs carrying one table means a download for that hash is
        # ambiguous and the module would take whichever came first in the file.
        # Every table counts, not just the default one: an edit asks for the
        # hash it was developed against, whichever table of its pack that was.
        # Two packs may carry one table -- that is what happens when a release
        # leaves the spectral table alone and revises the profiles, and
        # refusing it would mean retiring the older pack and breaking every
        # edit that still names it. What must stay unique is the pack itself,
        # so an edit naming one resolves to exactly one.
        unidentified = False
        ph = entry.get("pack_hash", "")
        if ph:
            if ph in seen:
                sys.exit(f"error: {name} and {seen[ph]} are the same pack ({ph}) -- publish one")
            seen[ph] = name
        else:
            # A pack published before pack_hash existed cannot gain one: its
            # files are what edits already fetched and must stay byte-identical,
            # and the hash lives inside pack.json. So it has no identity, and
            # the module resolves an edit against it by table, as it always did.
            #
            # Which means its tables must stay unique among the other packs that
            # also have none -- two of those carrying one table would be
            # genuinely ambiguous, with nothing to tell them apart. An
            # identified pack may share a table with it freely: that is what a
            # profile-only revision looks like, and an edit naming the newer one
            # resolves to it by pack_hash.
            unidentified = True
            for h in ([t["lut_hash"] for t in entry["tables"]]
                      if "tables" in entry else [entry["lut_hash"]]):
                k = "table:" + h
                if k in seen:
                    sys.exit(f"error: {name} and {seen[k]} both carry table {h} and neither "
                             f"declares a pack_hash -- an edit could not tell them "
                             f"apart; publish one")
                seen[k] = name
        # The published list darktable keeps holds one hash per pack -- the
        # pack_hash, or the table hash of a pack without one -- with nothing
        # saying which kind it is. Two packs mapping to one value there would
        # publish each other.
        ident = entry.get("pack_hash") or entry["lut_hash"]
        if ident in published:
            sys.exit(f"error: {name} and {published[ident]} would both be published "
                     f"as {ident} -- darktable could not tell them apart")
        published[ident] = name

        packs.append(entry)
        print(
            f"{name:<12} format {entry['pack_format']}  "
            f"{len(entry['files']):>3} files  {total / 1048576:.1f} MB"
            f"{'  (default)' if name == default_name else ''}"
        )
        for t in (entry.get("tables") or [{"lut_hash": entry["lut_hash"],
                                           "identifier": entry["lut_id"],
                                           "kind": "irradiance"}]):
            print(f"{'':<12}   table {t['lut_hash']}  {t['kind']:<11} "
                  f"{t['identifier']}")
        # after the pack it describes, not before it
        if unidentified:
            print(f"{'':<12}   no pack_hash: edits resolve to it by table")

    out = args.output or os.path.join(repo, "manifest.json")
    compare_with_previous(out, published, default_name)
    with open(out, "w") as f:
        json.dump({"format": 1, "packs": packs}, f, indent=2)
        f.write("\n")
    print(f"\nwrote {out}")


if __name__ == "__main__":
    try:
        main()
    except ValueError as e:
        sys.exit(f"error: {e}")
