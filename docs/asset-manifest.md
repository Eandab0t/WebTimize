# Asset manifest (`--manifest`)

`webtim ./site -o ./dist --hash --manifest assets.json` writes a JSON file that maps every hashable
asset's pre-hash name in the output graph to the name it ships under. Deployment pipelines, CDNs and
static-site frameworks can read it instead of guessing hashed names.

## Shape (schema v1)

```json
{
  "schema_version": 1,
  "tool": { "name": "webtim", "version": "0.3.0" },
  "hash_algorithm": "sha256",
  "hash_length": 8,
  "dry_run": false,
  "assets": [
    {
      "original": "css/app.css",
      "final": "css/app.5bd292c2.css",
      "sha256": "5bd292c2…",
      "type": "text/css",
      "hashed": true,
      "reason": null
    }
  ]
}
```

| Field | Meaning |
|---|---|
| `schema_version` | `1`; increments only on a breaking change to the shape |
| `hash_algorithm`, `hash_length` | The content hash and the number of hex characters used in a name |
| `dry_run` | `true` when written by `--dry-run` (the mapping is what a real build would produce) |
| `assets[]` | One entry per hashable file still in the output graph, sorted by `original` (byte order) |
| `original` | The asset's name relative to the output root with POSIX separators, just before hashing. It is the pre-hash name in the output graph, not necessarily a file in the input: `--webp` lists the converted `<name>.webp`, and `--avif` lists the added `<name>.avif` beside the kept original. Only `final` is guaranteed to name a file in the published output |
| `final` | Path relative to the output directory; equals `original` when not renamed |
| `sha256` | Hex digest of the bytes that ship; for a hashed asset these are the bytes its name encodes |
| `type` | MIME type from the extension (`text/css`, `text/javascript`, `image/png`, `font/woff2`, …) |
| `hashed` | Whether the file was renamed |
| `reason` | `null` when hashed; otherwise why it kept its name |

## Which assets are listed

Every file in the output graph whose extension is hashable: CSS, JavaScript, fonts (`.woff`,
`.woff2`, `.ttf`, `.otf`) and images (`.png`, `.jpg`, `.jpeg`, `.gif`, `.webp`, `.avif`, `.svg`).
HTML is not hashable — it is the entry point and is served `no-cache`.

Entries count output files, not input files: one input asset yields zero, one or two of them.

- **zero** — `inline_small` replaces an image's references with a `data:` URI and then deletes the
  file when no other text still mentions its name, so an inlined image has no entry; the source of a
  `--webp` replacement also leaves the graph in `_rename`, which keeps it only when some text still
  contains the old filename. That test is a word-boundary text match over the shipped text files,
  not a parsed reference, so a comment can keep a file that nothing loads.
- **one** — a copied or hashed asset, and `--webp`, where the converted `img/hero.webp` name
  replaces the source `img/hero.png` name.
- **two** — `--avif`, which adds `img/photo.avif` beside the kept `img/photo.png`; and the keep-both
  case in `_rename`, where that text match keeps the old file, so the renamed and unrenamed copies
  both ship.

## Converted assets (`--webp`, `--avif`)

A conversion runs before hashing, so it decides which entries exist and what they are named. Two
committed fixture builds pin the shape.

`--webp` replaces the source image (there is no `<picture>` fallback), so this build lists only the
converted name:

```json
{ "original": "img/hero.webp", "final": "img/hero.5f5a7a92.webp", "sha256": "5f5a7a92…", "type": "image/webp", "hashed": true, "reason": null }
```

`--avif` is additive: the input image stays as the fallback and the alternate is added beside it. The
`.avif` name was invented by the conversion and exists in no input tree; the kept fallback's
`original` happens to equal its input path:

```json
[
  { "original": "img/photo.avif", "final": "img/photo.avif", "sha256": "52234ace…", "type": "image/avif", "hashed": false, "reason": "hashing not enabled" },
  { "original": "img/photo.png", "final": "img/photo.png", "sha256": "e225507c…", "type": "image/png", "hashed": false, "reason": "hashing not enabled" }
]
```

With `--hash` those become `img/photo.<hash>.avif` and `img/photo.<hash>.png`. Resolve references
through the manifest (`original` → `final`) and never use `original` to locate an input file.

## Skip reasons

- `absolute URL reference, not renamed` — an `og:image`/manifest-style absolute URL still names it,
  so its URL cannot change; one copy keeps both references working.
- `<prefix>*<ext>: assembled at runtime in <file>, not renamed` — the page builds the path in
  JavaScript; renaming would break a URL no regex can rewrite.
- `referenced by <file>, not renamed` — a CSS/JS file names it (e.g. `import "./util.js"`);
  renaming it would break the import.
- `target name already exists, not renamed` — the computed name is already taken in the output.
- `hashing not enabled` — the manifest was requested without `--hash`.
- `not renamed: skipped by the hash pass` — a shipped hashable file the hash pass never examined,
  such as non-UTF-8 CSS/JS that is copied unchanged (that case also warns `not UTF-8, copied
  unchanged`). The entry still publishes the file's shipped path and digest, so a verifier checks
  an asset the manifest used to omit.

Each skip is reported as a build warning, so nothing is skipped silently.

## Determinism

The manifest depends only on the input bytes and the selected options:

- entries are sorted by `original`;
- `sha256` comes from the shipped bytes (CSS/JS are hashed after their references are rewritten, so
  changing an image changes the CSS/JS hash too);
- the JSON is serialised with sorted keys and a trailing newline.

Building the same input twice with the same options produces byte-identical manifests and
byte-identical output. `started_at` deliberately does not appear in the manifest. The browser
validation checked every entry's `final` file and `sha256` against the actual output; see
[BROWSER-VALIDATION.md](BROWSER-VALIDATION.md).

## Consuming it

```python
from urllib.parse import quote

assets = json.load(open("assets.json"))["assets"]
# `final` is the published name and the only one a request can use. It is a raw filesystem path -
# manifests carry names with spaces, `%`, `#`, `?` and non-ASCII text - so encode it the way the
# build encodes the references it writes: percent-encoded, with `/` kept.
# `original` is a lookup key for a pre-hash spelling; a name that is not a key here never reached
# the output (inlined, or replaced by `--webp`).
published = {a["original"]: a["final"] for a in assets}

def url_for(pre_hash_name):
    return "/" + quote(published[pre_hash_name], safe="/")
```

## Limits

- The manifest describes assets webtim could see by reference; runtime-constructed URLs are listed
  as skipped, not guessed. This includes literal filename prefixes such as `"/img/runtime-" + n`
  as well as directory prefixes.
- AVIF hashing: with `--hash` the kept original and its alternate become `<name>.<hash>.<ext>` and
  `<name>.<hash>.avif`, and each entry's `sha256` is the digest of that entry's own shipped bytes.
- The manifest is written atomically after the output is promoted, so it always describes the
  published build. If the build fails, any previous manifest is left untouched.
- `--manifest` may not be inside the output directory (promotion replaces it) or inside the input
  directory (a build must not modify its input), and may not share a path with `--report` or the
  generated server config. Those are rejected before the build starts.
