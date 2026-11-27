# darktable-spektrafilm

Spectral data packs for the [_spektrafilm_](https://github.com/darktable-org/darktable/pull/21534)
module in [darktable](https://github.com/darktable-org/darktable).

The module simulates the physical chain a photograph goes through on film —
spectral sensitivity, development with inter-layer coupler inhibition, and
printing through a paper's own spectral response. It needs measured spectral
data to do that, and this repository is where it fetches it from.

The data is [spektrafilm](https://github.com/andreavolpato/spektrafilm) by
Andrea Volpato, redistributed unmodified under CC BY-SA 4.0. Nothing here is
original work beyond the packaging — see [licensing](#licensing) below.

## What a pack is

A pack is one directory holding everything the module needs to render:

| file | what it is |
| --- | --- |
| `pack.json` | colour matching functions, illuminant SPDs, dichroic filter transmittances, spectral locus, neutral print filter calibrations, per-film render defaults |
| `spectra_lut.f32` | the spectral upsampling table, float16, with a header carrying its identity hash |
| `spectra_lut_<identifier>.f32` | further tables, `pack_format` 3 only, named in `pack.json` |
| `profiles/*.json` | one film or paper stock each: characteristic curves, spectral sensitivities, dye densities, grain and halation parameters |

Packs are identified by **`pack_hash`**, a hash over everything in them that
decides a render: the model constants, every profile, and the tables carried.
Every darktable edit records the pack it was developed against, and fetches
that one back.

A version string cannot stand in for it — an editable dev install reports
whatever `pyproject.toml` happens to say, so two materially different checkouts
claim the same version. Nor can the spectral table's own hash: a release can
carry a table forward byte-identical while its profiles move. `hanatos2025` is
the same bytes in 0.3.3 and 0.3.4, yet every one of the 31 profiles differs
between them, by up to 0.42 density on the print films. Two packs would then
answer to one identity and render differently.

Packs published before `pack_hash` existed have none and cannot gain one — the
hash lives inside `pack.json`, and changing that would change the files edits
already fetched. `packs/0.3.3` is the only such pack. darktable recognises an
edit that predates the field by its own params version and keeps it on a pack
that declares no identity either, which is why 0.3.3 must stay published.

## Available packs

| pack | spektrafilm | `pack_hash` | tables | profiles | size |
| --- | --- | --- | --- | --- | --- |
| `packs/0.3.3` | 0.3.3 | — | `565f4ec4` `hanatos2025` | 31 (22 filming, 9 printing) | 8.5 MB |
| `packs/0.3.4` | 0.3.4 (experimental) | `e7405541` | `565f4ec4` `hanatos2025`, `c4c0a75a` `arctic2026beta04` | 31 (22 filming, 9 printing) | 12.8 MB |

`packs/0.3.3` is the default: a fresh edit gets it, and 0.3.4 is reached by
choosing one of its tables in the module, or fetched with the module's "check
for data pack updates" button, which installs it beside 0.3.3 without moving
any existing edit. `arctic2026beta04` is a reflectance
table and a beta — it renders differently from `hanatos2025`, not better.

Older packs are kept rather than deleted, and this is load-bearing rather than
tidiness. When darktable opens an edit whose recorded table is not installed, it
offers to fetch precisely that pack from here; dropping the entry turns that
offer into "no pack with that spectral table is published". Being listed in the
manifest is also what makes a pack usable at all on a fresh install — see
[published packs](#published-packs).

One caveat worth stating plainly: the recorded hash pins the *data*, not the
module code. darktable's own rendering changes between releases, so fetching
the original pack reproduces the spectral table an edit was made with — not
necessarily the exact image it produced.

## Layout

```
manifest.json              index: every pack, every file, every checksum
packs/<version>/           one pack per release
  pack.json
  spectra_lut.f32
  profiles/*.json
LICENSE                    CC BY-SA 4.0 + the spektrafilm preamble, verbatim
CHANGELOG.txt              what the packaging changes, as the license asks
tools/spektrafilm_export_data.py  exports a pack from an installed spektrafilm
tools/make_manifest.py     regenerates manifest.json from the packs
```

## How darktable uses this

The module looks for a pack in two places, in order:

1. `<user data>/darktable/spektrafilm/` — installed by hand. Always preferred,
   and never overwritten by anything downloaded.
2. `<user data>/darktable/spektrafilm/packs/<hash>/` — downloaded, one
   directory per pack, named for its `pack_hash`, or for its default table's
   `lut_hash` when it declares none. Packs sharing a table, as 0.3.3 and 0.3.4
   do, therefore install side by side.

`<user data>` is `$XDG_DATA_HOME`, so `~/.local/share` on a default Linux
setup. Not the config directory, and not the cache: a pack cannot be rebuilt
from anything on the machine, so clearing the cache would leave every edit made
against an older spectral table unreproducible until it was fetched again.

A downloaded pack is only used if it is *published* — see below. The
hand-installed directory is not subject to that.

If neither carries the table the current edit recorded, the module offers to
fetch the matching one. If you decline, or the download fails, it renders with
whatever pack it does have and shows a mismatch warning rather than refusing to
render.

### Published packs

Every time darktable reads the manifest it records the identity of each entry:
its `pack_hash`, or the default table's `lut_hash` for a pack that declares
none (only `packs/0.3.3`). From then on a pack under `packs/` is used only if
its identity is on that list. darktable reads the identity back from the
installed `pack.json`, so the `pack_hash` in the manifest must be exactly the one
in the pack — `make_manifest.py` copies it from there and recomputes it from the
pack's contents.

- The list is only ever added to, never cleared. Dropping an entry from the
  manifest does not take the pack away from anyone who has already seen it, but
  a fresh install can no longer fetch or use it.
- The module's built-in looks (presets) are offered only while a published pack
  is in use.
- Until darktable has read a manifest at all there is no list, and every
  installed pack is used as before.
- A pack copied into `packs/` by hand, for testing one that is not published
  yet, is used only while the `default_pack` preference names it.

### Preferences

Downloads read files straight out of this repository's tree over HTTPS. **Git
is not required** — no clone, no submodule, no libgit2. These preferences
control it, all under `plugins/darkroom/spektrafilm/` in `darktablerc`:

| key | default | meaning |
| --- | --- | --- |
| `repository` | `darktable-org/darktable-spektrafilm` | `owner/repo` to read from |
| `ref` | `main` | tag or branch to read at |
| `default_pack` | empty | `pack_hash` or table hash (8 hex digits) of an *installed* pack that new edits use instead of the manifest's default. Nothing is downloaded for it. It is also the only way to use a pack under `packs/` that no manifest lists |

The default tracks `main`. The manifest and the files it lists are fetched in
one pass, so a branch moving mid-download cannot install mismatched data — the
per-file checksum catches it and the install is discarded. A tag is still worth
cutting once the pack set settles: an immutable ref is what lets an old edit
fetch the exact spectral table it was developed against, where a branch hands
over whatever is current.

### Installing by hand instead

Downloads are entirely optional. To skip them, copy a pack's contents into your
darktable config directory:

```sh
mkdir -p ~/.local/share/darktable/spektrafilm
cp -r packs/0.3.3/. ~/.local/share/darktable/spektrafilm/
```

That directory takes precedence over anything the module has downloaded, so
this is also how you pin a specific pack.

## The manifest

`manifest.json` is the index the module reads first. Each entry names a pack,
its table hash, where it lives, and a sha256 for every file in it:

```json
{
  "format": 1,
  "packs": [
    {
      "lut_id": "irradiance_xy_tc@0.3.4",
      "lut_hash": "565f4ec4",
      "pack_hash": "e7405541",
      "pack_format": 3,
      "spektrafilm_version": "0.3.4",
      "base": "packs/0.3.4",
      "files": [
        { "path": "pack.json", "size": 68789, "sha256": "8d5b4e64…" }
      ],
      "tables": [
        { "identifier": "hanatos2025", "kind": "irradiance",
          "lut_hash": "565f4ec4", "file": "spectra_lut.f32" },
        { "identifier": "arctic2026beta04", "kind": "reflectance",
          "lut_hash": "c4c0a75a", "file": "spectra_lut_arctic2026beta04.f32",
          "scene_illuminant": "D65" }
      ]
    }
  ]
}
```

Every file is verified against its checksum before it is installed, and a file
with no checksum is refused outright. A corrupt spectral LUT does not fail
loudly — it renders plausibly wrong — which is why there is no unverified path.

`lut_hash` names the pack's *default* table; `tables` lists them all, default
first. The pack flagged `default` is what a fresh edit gets. Every other pack is
fetched when an edit asks for it by `pack_hash`, or for any table it carries.

**Packs are emitted oldest first, and that order is load-bearing.** darktable
takes the first entry carrying the table an edit asks for, and once a release
leaves the table unchanged, several packs carry it. An edit recording no
`pack_hash` predates pack identity, so the oldest pack holding its table is the
one it was made with. `make_manifest.py` sorts version components numerically
for this reason — `0.3.10` is newer than `0.3.9` and sorts before it as text.

### Pack format

`pack_format` versions the *container*, not the data. It is copied from
`pack.json` and republished here so darktable can tell from the manifest alone
whether it could load a pack — otherwise it only finds out after downloading
the whole thing.

It is mandatory in both places. There is no format that predates the field, so
a pack without one is a hand-edited or truncated `pack.json`, not an older
revision — darktable refuses it and `make_manifest.py` refuses to publish it.

A darktable build declares the range it reads (`SF_PACK_FORMAT_MIN`/`MAX`).
Packs outside it are skipped during selection, and asking for one specifically
reports "that data pack needs a newer darktable" rather than a generic failure.
An older pack an old edit needs therefore stays fetchable indefinitely, as long
as its format is still supported and the entry is still published.

`pack_format` 3 adds the `spectral_upsampling` block: a pack may carry several
tables, and each is named with its kind. A reflectance table must also name the
scene illuminant it was recovered under, because the runtime projects
chromaticity under that white rather than the film's:

```json
"spectral_upsampling": [
  { "identifier": "hanatos2025", "kind": "irradiance",
    "file": "spectra_lut.f32", "default": true },
  { "identifier": "arctic2026beta04", "kind": "reflectance",
    "file": "spectra_lut_arctic2026beta04.f32", "scene_illuminant": "D65" }
]
```

This needed a bump rather than being additive: a format 2 reader handed such a
pack loads `spectra_lut.f32`, ignores the rest, and then reports a table match
to an edit developed against one of the others.

Bump `pack_format` only when the layout changes in a way an older reader would
get *wrong*. Adding a field an older reader ignores is not that; moving or
redefining one is. `pack.json` is a permissive JSON object, so a silently
changed meaning would parse cleanly and render incorrectly — the version is the
only thing standing between that and a clear error.

## Adding a pack

1. Export it from the spektrafilm Python package with

   ```sh
   ./tools/spektrafilm_export_data.py -o packs/<version>
   ```

   A release shipping the spectral-LUT registry exports several upsampling
   tables and writes `pack_format` 3; pick them with `--tables` and say which
   one a fresh edit gets with `--default-table`. An older release has one
   table and writes `pack_format` 2.
2. Drop it in as `packs/<version>/`. **Add, never replace.** Every published
   pack stays published: an edit that names one reproduces only while it is
   fetchable, and removing an entry turns that into "no pack with that spectral
   table is published".
3. Regenerate the manifest and commit:

   ```sh
   ./tools/make_manifest.py --default 0.3.3   # or pass the repo root explicitly
   ```

   With no argument it assumes it is sitting in `<repo>/tools/`, so it works
   from anywhere in the checkout. It also accepts the repo root, `packs/`, or a
   single pack directory.

   `--default` has to be passed on every run: without it the newest pack becomes
   the default, which is what every fresh edit everywhere then gets. The script
   says so when the default changes from the previous manifest, and warns when a
   previously published pack is no longer listed.

   Never edit a file inside a pack after exporting it. `pack_hash` covers the
   profiles and `pack.json`, and a changed file under the old hash would reach
   nobody who already has that pack. `make_manifest.py` recomputes the hash and
   refuses such a pack; re-export it instead, which makes it a new pack.

4. Note the export in `CHANGELOG.txt`, which is where the license asks changes
   be recorded.
5. Push. darktable reads whichever ref the `ref` preference names — `main` by
   default, so a branch is only seen by someone who has pointed at it. A tag is
   preferable where one exists: an immutable ref is what lets an old edit fetch
   the exact data it was developed against, where a branch hands over whatever
   is current.

### Checking a pack before publishing

```sh
./tools/check_profiles.py packs/0.3.3
```

Each profile carries its density curves twice — sampled in `density_curves`,
and as fitted sigmoid parameters in `density_curves_model` — and darktable
renders from the model. This reconstructs every model row and reports which
sampled column it reproduces, which catches a bad fit before it ships as a
wrong render.

It also settles an ambiguity the file format leaves open: the model's outer
axis is the channel for a colour stock and the development time for a
mono one, and nothing in the file says which. Reconstruction proves it.
`--strict` additionally fails on profiles that read correctly only because
their model rows are identical copies — correct by accident, and only until
the exporter changes.

`make_manifest.py` derives everything from the files themselves — hand-editing
the manifest makes it drift from the pack, and the module's failure mode for
that is a checksum error with no explanation. It also enforces the same limits
the module does (path shape, file count, size caps, the supported `pack_format`
range, at most 8 tables per pack, a `profiles/` directory), recomputes each
`pack_hash` from the pack's contents and refuses one that no longer matches,
refuses two packs with the same `pack_hash` or that darktable would record as
the same published identity, refuses two *unidentified* packs carrying one
table (nothing could tell them apart), and checks each LUT's payload length
against its own header. That last one matters: a truncated LUT passes the
module's cheap header check and only shows up later as a wrong render.

## Licensing

**The data is CC BY-SA 4.0, © 2026 Andrea Volpato.** Every profile carries that
notice in its own `metadata` block. `LICENSE` is a byte-exact copy of upstream's
[`SPEKTRAFILM_LICENSE.txt`](https://github.com/andreavolpato/spektrafilm/blob/main/SPEKTRAFILM_LICENSE.txt),
which contains the full CC BY-SA 4.0 legal text preceded by the author's own
preamble. It is copied unchanged because the author asks that it not be
modified; changes to the packaging go in `CHANGELOG.txt` instead.

If you redistribute these files or anything derived from them — in any format,
in any context — the attribution must travel with them:

```
spektrafilm by Andrea Volpato
https://github.com/andreavolpato/spektrafilm
Licensed CC BY-SA 4.0
```

Derivatives stay CC BY-SA 4.0 and must note that they were modified. Read
`LICENSE` in full; the author also states several things asked beyond the legal
floor, including not repackaging the data as a paid product and not training
commercial AI models on it.

**The tooling is GPL-3.0-or-later**, matching darktable, and covers only
`tools/`. It is not a derivative of the profiles and does not encode any of
their content.

The spektrafilm *code* upstream is GPLv3; only the profile and LUT data is
CC BY-SA 4.0. This repository contains data, not code, apart from `tools/`.

### Data provenance

The profiles were built by processing published measurement data. Each one
records its own sources in `metadata.datasource`; in summary they draw on Kodak
and Fujifilm datasheets, scientific publications and technical material, and
these public reflectance datasets:

- [Otsu et al. spectral reflectance](https://github.com/enneract/otsu2018)
- [Munsell colours](https://zenodo.org/records/3269912)
- [NIST human skin reflectance](https://www.nist.gov/programs-projects/reflectance-measurements-human-skin)
- [Forest colours](https://zenodo.org/records/3269920)
- [Japan colours](https://zenodo.org/records/5217752)

Original measurement data remains the property of the respective holders.

## Citing

If you use these profiles in your work, please cite the spektrafilm project —
see [`CITATION.cff`](https://github.com/andreavolpato/spektrafilm) upstream.
