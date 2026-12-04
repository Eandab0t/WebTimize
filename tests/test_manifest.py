import base64
import hashlib
import json
import posixpath
import re
from pathlib import PurePosixPath
from urllib.parse import unquote

import pytest
from click.testing import CliRunner
from PIL import features

from tests.conftest import banner_png, png
from webtim import __version__
from webtim.build import MANIFEST_SCHEMA, BuildError, build
from webtim.cli import main

# A real 2x2 GIF, well under any inline threshold used below.
TINY_GIF = base64.b64decode("R0lGODlhAgACAIAAAAAAAP///yH5BAEAAAAALAAAAAACAAIAAAICRAEAOw==")

# The six keys every asset entry publishes; both `_manifest` branches must agree on them.
ENTRY_KEYS = {"original", "final", "sha256", "type", "hashed", "reason"}

# The pipeline rewrites these in place on every build (minification), and rewrites refs inside
# them whenever the asset graph changes, so their shipped bytes are not their input's.
IN_PLACE_REWRITTEN = {".css", ".js"}


def run(args):
    result = CliRunner().invoke(main, [str(a) for a in args])
    assert result.exit_code == 0, result.output
    return result


def test_manifest_maps_hashed_assets_and_records_skips(site_dir, tmp_path):
    manifest, out = tmp_path / "assets.json", tmp_path / "out"
    run([site_dir, "-o", out, "--hash", "--manifest", manifest])
    data = json.loads(manifest.read_text())
    assert data["schema_version"] == 1
    assert data["hash_algorithm"] == "sha256" and data["hash_length"] == 8
    by_original = {entry["original"]: entry for entry in data["assets"]}
    css = by_original["css/app.css"]
    assert css["hashed"] is True and css["final"].startswith("css/app.")
    assert css["type"] == "text/css" and css["reason"] is None
    # banner.png is named by an absolute og:image URL: kept under its original name, reason recorded
    banner = by_original["img/banner.png"]
    assert banner["hashed"] is False and banner["final"] == "img/banner.png"
    assert "absolute URL" in banner["reason"]
    for entry in data["assets"]:
        if entry["hashed"]:
            shipped = (out / entry["final"]).read_bytes()
            assert hashlib.sha256(shipped).hexdigest() == entry["sha256"]


def test_manifest_publishes_exactly_the_schema_its_consumers_read(tmp_path):
    """The real export path, checked against the contract Inspector's verify depends on.

    Inspector freezes a copy of this schema as a fixture; if a key, type or value here changes,
    this test fails in the producer instead of leaving that fixture silently stale.
    """
    site = tmp_path / "site"
    (site / "css").mkdir(parents=True)
    (site / "img").mkdir()
    (site / "index.html").write_text('<link href="css/a.css" rel="stylesheet">')
    (site / "css" / "a.css").write_text("body{color:red}")
    # Nothing transforms an SVG: no flags are passed, and it is not CSS/JS or a convertible image.
    (site / "img" / "keep.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"></svg>')
    manifest_path = tmp_path / "assets.json"
    run([site, "-o", tmp_path / "out", "--hash", "--manifest", manifest_path])
    data = json.loads(manifest_path.read_text())

    assert set(data) == {
        "schema_version", "tool", "hash_algorithm", "hash_length", "dry_run", "assets"
    }
    assert data["schema_version"] == MANIFEST_SCHEMA == 1
    assert set(data["tool"]) == {"name", "version"}
    assert data["tool"]["name"] == "webtim"
    assert isinstance(data["tool"]["version"], str) and data["tool"]["version"]
    # Inspector trusts these values structurally, so the producer must agree with itself: a version
    # bump that forgets the manifest, or a hash length that disagrees with the names it writes,
    # fails here rather than only in a consumer's frozen fixture.
    assert data["tool"]["version"] == __version__
    assert data["hash_algorithm"] == "sha256"
    assert data["hash_length"] == 8
    assert data["dry_run"] is False
    assert data["assets"]
    for entry in data["assets"]:
        assert set(entry) == ENTRY_KEYS
        for key in ("original", "final"):
            value = entry[key]
            assert isinstance(value, str) and value
            path = PurePosixPath(value)
            assert not path.is_absolute() and ".." not in path.parts and "\\" not in value
        assert re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])
        assert isinstance(entry["type"], str) and "/" in entry["type"]
        assert isinstance(entry["hashed"], bool)
        assert entry["reason"] is None or isinstance(entry["reason"], str)
        if entry["hashed"]:
            # The published hash_length is the length of the digest segment in the filename, and
            # that segment must be the leading prefix of the entry's own full digest.
            name_hash = re.search(r"\.([0-9a-f]+)\.[^.]+$", entry["final"])
            assert name_hash is not None, entry["final"]
            assert len(name_hash.group(1)) == data["hash_length"], entry["final"]
            assert name_hash.group(1) == entry["sha256"][: data["hash_length"]], entry["final"]
    assert any(entry["hashed"] for entry in data["assets"]), "the hashed branch must hash something"

    # `_manifest` builds entries in a second branch when hashing is off; it must publish the
    # same six keys, or a consumer reading a non-hashed manifest sees a different shape.
    unhashed_path, unhashed_out = tmp_path / "unhashed.json", tmp_path / "out-unhashed"
    run([site, "-o", unhashed_out, "--manifest", unhashed_path])
    unhashed = json.loads(unhashed_path.read_text())
    assert set(unhashed) == set(data)
    untouched = []
    for entry in unhashed["assets"]:
        assert set(entry) == ENTRY_KEYS
        assert entry["hashed"] is False and entry["final"] == entry["original"]
        assert isinstance(entry["type"], str) and "/" in entry["type"]
        # Unhashed means the asset ships under its input name, so the declared digest must be the
        # digest of the promoted bytes: a stale or transformed copy would otherwise pass a
        # shape-only check. The equality also proves the digest's 64-hex shape, so nothing here
        # repeats that check; the loop is not vacuous because it must claim at least one asset.
        written = (unhashed_out / entry["final"]).read_bytes()
        assert hashlib.sha256(written).hexdigest() == entry["sha256"], entry["original"]
        # The untouched-input claim only holds for an asset no transform rewrites. Minification
        # rewrites CSS/JS in place every build, and a converted image ships under a name its input
        # never had, so those entries are excluded instead of being asserted false.
        source = site / entry["final"]
        if source.suffix not in IN_PLACE_REWRITTEN and source.exists():
            assert source.read_bytes() == written, entry["original"]
            untouched.append(entry["original"])
    assert untouched, "the untouched-input claim needs at least one asset that no transform rewrites"


def test_unhashed_manifest_stays_true_when_a_conversion_rewrites_the_stylesheet(tmp_path):
    """`--webp` without `--hash`: the stylesheet legitimately changes, the manifest must still be true.

    The PNG is converted to WebP and then dropped, so the CSS that names it is rewritten to the
    new URL (on top of the minification every build applies). Nothing about the converted entry
    can be compared with an input file -- no file of that name ever existed -- so the manifest's
    digest is the only truth available there, and the untouched-input check belongs on the asset
    no transform touched.
    """
    site = tmp_path / "site"
    (site / "css").mkdir(parents=True)
    (site / "img").mkdir()
    (site / "index.html").write_text('<link href="css/app.css" rel="stylesheet">')
    (site / "css" / "app.css").write_text(
        '.hero { background: url("../img/banner.png") no-repeat; }\nbody{color:red}\n'
    )
    # already minimal and referencing no converted file: the minifier is a no-op on these bytes
    (site / "css" / "plain.css").write_text("body{color:red}")
    (site / "img" / "banner.png").write_bytes(banner_png())
    (site / "img" / "keep.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"></svg>')
    manifest, report = tmp_path / "assets.json", tmp_path / "report.json"
    out = tmp_path / "out"
    run([site, "-o", out, "--webp", "--manifest", manifest, "--report", report])

    assert json.loads(report.read_text())["transformations"]["webp"] == 1
    data = json.loads(manifest.read_text())
    by_original = {entry["original"]: entry for entry in data["assets"]}

    # The input PNG is gone, replaced by a name it never had in the input tree.
    assert "img/banner.png" not in by_original
    converted = by_original["img/banner.webp"]
    assert converted["hashed"] is False and converted["final"] == "img/banner.webp"
    assert not (site / converted["final"]).exists()
    shipped = (out / converted["final"]).read_bytes()
    assert hashlib.sha256(shipped).hexdigest() == converted["sha256"]

    # Yes: the shipped stylesheet legitimately differs from its input -- it is minified and the
    # url() now names the converted file. The manifest's digest must describe those shipped bytes.
    css = by_original["css/app.css"]
    shipped_css = (out / css["final"]).read_bytes()
    assert hashlib.sha256(shipped_css).hexdigest() == css["sha256"]
    assert shipped_css != (site / "css" / "app.css").read_bytes()
    assert b"img/banner.webp" in shipped_css and b"img/banner.png" not in shipped_css

    # A stylesheet the minifier leaves alone still ships its input bytes exactly, and so does the
    # SVG: the untouched-input claim survives for every asset the producer does not rewrite.
    for name in ("css/plain.css", "img/keep.svg"):
        entry = by_original[name]
        written = (out / entry["final"]).read_bytes()
        assert hashlib.sha256(written).hexdigest() == entry["sha256"], name
        assert (site / name).read_bytes() == written, name


@pytest.mark.skipif(not features.check("avif"), reason="Pillow has no AVIF support")
def test_unhashed_manifest_keeps_the_avif_fallback_and_its_input_bytes(tmp_path):
    """`--avif` without `--hash`: the original stays as the `<picture>` fallback, so it is untouched.

    The other conversion path (WebP) renames the image and drops the original, which is why the
    untouched-input claim cannot apply to it. AVIF is additive instead: `name.png` is kept byte for
    byte as the fallback source, `name.avif` is a new name the input never had, and a CSS `url()`
    has no `<picture>` slot so the stylesheet keeps naming the original file.
    """
    site = tmp_path / "site"
    (site / "css").mkdir(parents=True)
    (site / "img").mkdir()
    (site / "index.html").write_text(
        '<link href="css/app.css" rel="stylesheet">\n<img src="img/banner.png" alt="b">\n'
    )
    (site / "css" / "app.css").write_text(
        '.hero { background: url("../img/banner.png") no-repeat; }\nbody{color:red}\n'
    )
    (site / "img" / "banner.png").write_bytes(banner_png())
    manifest, report = tmp_path / "assets.json", tmp_path / "report.json"
    out = tmp_path / "out"
    run([site, "-o", out, "--avif", "--manifest", manifest, "--report", report])

    assert json.loads(report.read_text())["transformations"]["avif"] == 1
    data = json.loads(manifest.read_text())
    by_original = {entry["original"]: entry for entry in data["assets"]}
    # both the fallback and the alternate are published, each under its own name
    assert set(by_original) == {"css/app.css", "img/banner.avif", "img/banner.png"}

    # the digest claim is unconditional: every unhashed entry describes the bytes actually shipped
    for entry in data["assets"]:
        assert entry["hashed"] is False and entry["final"] == entry["original"]
        shipped = (out / entry["final"]).read_bytes()
        assert hashlib.sha256(shipped).hexdigest() == entry["sha256"], entry["original"]

    # the fallback keeps its input name, MIME type and input bytes: this fails if the producer ever
    # starts dropping the original after converting it
    fallback = by_original["img/banner.png"]
    assert fallback["type"] == "image/png"
    assert (site / fallback["final"]).read_bytes() == (out / fallback["final"]).read_bytes()

    # the alternate is additive: a name no input file had, an AVIF type, and smaller than the PNG
    alternate = by_original["img/banner.avif"]
    assert alternate["type"] == "image/avif" and not (site / alternate["final"]).exists()
    assert (out / alternate["final"]).stat().st_size < (out / fallback["final"]).stat().st_size

    # the reference is rewritten where a fallback slot exists, and that slot keeps the original
    html = (out / "index.html").read_bytes()
    assert b"<picture>" in html and b"</picture>" in html
    assert re.search(rb'srcset="?img/banner\.avif"? type="?image/avif"?', html)
    assert re.search(rb'src="?img/banner\.png"?', html)
    # a CSS url() has no <picture> slot, so the stylesheet keeps naming the original, which exists
    css = (out / "css" / "app.css").read_bytes()
    assert b"img/banner.png" in css and b".avif" not in css
    assert css != (site / "css" / "app.css").read_bytes()  # minified, hence scoped out below


@pytest.mark.skipif(not features.check("avif"), reason="Pillow has no AVIF support")
def test_avif_with_hash_publishes_both_same_stem_entries_and_rewrites_their_refs(tmp_path):
    """`--avif --hash`: one input image becomes two hashed entries that share its stem.

    `to_avif` keeps the PNG as the `<picture>` fallback and adds `img/pic.avif`; `hash_names` then
    renames both leaves and rewrites the `src`/`srcset` pair it just wrote. The manifest must list
    two entries whose digests are the bytes shipping under their hashed names, and those rewritten
    references must resolve - a digest of the pre-hash bytes, or a reference left naming a renamed
    file, publishes a 404 behind a manifest that looks internally consistent.
    """
    site = tmp_path / "site"
    (site / "img").mkdir(parents=True)
    (site / "index.html").write_text('<img src="img/pic.png" alt="p">\n')
    (site / "img" / "pic.png").write_bytes(banner_png())
    manifest = tmp_path / "assets.json"
    out = tmp_path / "out"
    run([site, "-o", out, "--avif", "--hash", "--manifest", manifest])

    data = json.loads(manifest.read_text())
    by_original = {entry["original"]: entry for entry in data["assets"]}
    assert set(by_original) == {"img/pic.avif", "img/pic.png"}

    fallback, alternate = by_original["img/pic.png"], by_original["img/pic.avif"]
    assert fallback["type"] == "image/png" and alternate["type"] == "image/avif"
    # one stem, two suffix-distinguished hashed names, both published
    assert re.fullmatch(r"img/pic\.[0-9a-f]{8}\.png", fallback["final"]), fallback["final"]
    assert re.fullmatch(r"img/pic\.[0-9a-f]{8}\.avif", alternate["final"]), alternate["final"]
    assert fallback["hashed"] is True and alternate["hashed"] is True
    for entry in data["assets"]:
        shipped = (out / entry["final"]).read_bytes()
        assert hashlib.sha256(shipped).hexdigest() == entry["sha256"], entry["final"]
        # the name encodes that same digest, so neither entry can describe the other's bytes
        assert entry["final"].split(".")[-2] == entry["sha256"][:8], entry["final"]
    assert fallback["sha256"] != alternate["sha256"]
    assert not (out / "img" / "pic.png").exists(), "the unhashed fallback name must not ship too"

    # the <picture> pair names the hashed files, and every spelling it uses resolves in the output
    html = (out / "index.html").read_text()
    assert "<picture>" in html and "</picture>" in html
    refs = re.findall(r'(?:src|srcset)="?([^"\s>]+)"?', html)
    assert sorted(refs) == sorted([fallback["final"], alternate["final"]]), refs
    for ref in refs:
        assert (out / ref).is_file(), ref


def test_unhashed_manifest_omits_an_inlined_asset_and_verifies_what_ships(tmp_path):
    """`--inline-small` without `--hash`: the file inlined away is dropped after the graph changes.

    Two images qualify for inlining. One is named only from the stylesheet, so it is replaced with
    a data URI and its file disappears. The other is still named by an absolute `og:image` URL,
    which cannot be rewritten, so `still_used` keeps its file as the fallback. The manifest is
    emitted from the rewritten site, so it must describe what ships and nothing that does not.
    """
    site = tmp_path / "site"
    (site / "css").mkdir(parents=True)
    (site / "img").mkdir()
    (site / "index.html").write_text(
        '<link href="css/app.css" rel="stylesheet">\n'
        '<meta property="og:image" content="https://example.com/img/dot.png">\n'
        '<img src="img/dot.png" alt="dot">\n'
        '<img src="img/big.png" alt="big">\n'
    )
    (site / "css" / "app.css").write_text(
        '.dot { background: url("../img/tiny.gif") no-repeat; }\nbody{color:red}\n'
    )
    (site / "img" / "dot.png").write_bytes(png((2, 2)))
    (site / "img" / "big.png").write_bytes(banner_png())
    (site / "img" / "tiny.gif").write_bytes(TINY_GIF)
    manifest, report = tmp_path / "assets.json", tmp_path / "report.json"
    out = tmp_path / "out"
    run([site, "-o", out, "--inline-small", "500", "--manifest", manifest, "--report", report])

    assert json.loads(report.read_text())["transformations"]["inlined"] == 2
    data = json.loads(manifest.read_text())
    by_original = {entry["original"]: entry for entry in data["assets"]}

    # (a) the asset inlined away is neither shipped nor listed
    assert not (out / "img" / "tiny.gif").exists()
    assert set(by_original) == {"css/app.css", "img/big.png", "img/dot.png"}

    # (b) every listed entry names a file that is actually in the output
    for entry in data["assets"]:
        assert (out / entry["final"]).is_file(), entry["final"]

    # (c) every remaining digest is over the shipped bytes, and the images the run did not rewrite
    # still ship their input bytes exactly
    for entry in data["assets"]:
        shipped_file = out / entry["final"]
        shipped = shipped_file.read_bytes()
        assert hashlib.sha256(shipped).hexdigest() == entry["sha256"], entry["final"]
        if shipped_file.suffix not in IN_PLACE_REWRITTEN:
            assert (site / entry["final"]).read_bytes() == shipped, entry["final"]

    # The stylesheet really carries the inlined bytes and no longer names the dropped file, while
    # the kept original is still named where the rewrite could not reach it - which is why it ships.
    shipped_css = (out / "css" / "app.css").read_bytes()
    assert b"data:image/gif;base64," in shipped_css and b"tiny.gif" not in shipped_css
    shipped_html = (out / "index.html").read_bytes()
    assert b"data:image/png;base64," in shipped_html and b"img/big.png" in shipped_html
    assert b"https://example.com/img/dot.png" in shipped_html


def test_hashed_manifest_after_inlining_matches_the_rewritten_graph(tmp_path):
    """`--inline-small --hash`: inlining drops a file before hashing rewrites the graph.

    The GIF is named only from the stylesheet, so it becomes a data URI and its file is deleted
    before `hash_names` runs, which is why no entry may name it under any name. The CSS itself and
    the large PNG are then hashed and every reference to them rewritten; the PNG still named by an
    absolute `og:image` URL cannot be hashed, so it ships untouched as the kept fallback.
    """
    site = tmp_path / "site"
    (site / "css").mkdir(parents=True)
    (site / "img").mkdir()
    (site / "index.html").write_text(
        '<link href="css/app.css" rel="stylesheet">\n'
        '<meta property="og:image" content="https://example.com/img/dot.png">\n'
        '<img src="img/dot.png" alt="dot">\n'
        '<img src="img/big.png" alt="big">\n'
    )
    (site / "css" / "app.css").write_text(
        '.dot { background: url("../img/tiny.gif") no-repeat; }\n'
        '.big { background: url("../img/big.png") no-repeat; }\n'
        'body{color:red}\n'
    )
    (site / "img" / "dot.png").write_bytes(png((2, 2)))
    (site / "img" / "big.png").write_bytes(banner_png())
    (site / "img" / "tiny.gif").write_bytes(TINY_GIF)
    manifest, report = tmp_path / "assets.json", tmp_path / "report.json"
    out = tmp_path / "out"
    run([site, "-o", out, "--inline-small", "500", "--hash",
         "--manifest", manifest, "--report", report])

    data = json.loads(manifest.read_text())
    by_original = {entry["original"]: entry for entry in data["assets"]}

    # (a) the inlined-away file is gone, and no entry names it under its original or hashed name
    assert not any("tiny.gif" in entry["original"] or "tiny.gif" in entry["final"]
                   for entry in data["assets"])

    # (b) every entry names a file that is actually in the shipped tree
    for entry in data["assets"]:
        assert (out / entry["final"]).is_file(), entry["final"]

    # ...and the dropped file is not on disk either, so nothing was written under a stray name
    images = sorted(p.name for p in (out / "img").iterdir())
    assert len(images) == 2, images
    assert "dot.png" in images
    assert any(name.startswith("big.") and name.endswith(".png") for name in images), images
    transformations = json.loads(report.read_text())["transformations"]
    assert transformations["inlined"] == 2
    assert transformations["dropped"] == 1
    assert transformations["hashed"] == 2 and transformations["hashed_skipped"] == 1
    # (c) every digest is over the shipped bytes, and the entry that could not be hashed ships its
    # input bytes exactly. The hashed-name/digest invariant is already pinned by the contract test
    # above for every hashed entry, so it is not repeated here.
    for entry in data["assets"]:
        shipped = (out / entry["final"]).read_bytes()
        assert hashlib.sha256(shipped).hexdigest() == entry["sha256"], entry["final"]
        if not entry["hashed"]:
            assert (site / entry["final"]).read_bytes() == shipped, entry["final"]
    kept = by_original["img/dot.png"]
    assert kept["hashed"] is False and kept["final"] == "img/dot.png"
    assert "absolute URL" in kept["reason"]
    assert by_original["css/app.css"]["hashed"] is True
    assert by_original["img/big.png"]["hashed"] is True

    # (d) every reference in the shipped stylesheet and page that is not a data URI or an external
    # URL resolves to a file the build wrote - the rewritten names, never the pre-hash ones
    css = (out / by_original["css/app.css"]["final"]).read_text()
    html = (out / "index.html").read_text()
    assert "data:image/gif;base64," in css and "tiny.gif" not in css
    assert by_original["img/big.png"]["final"] in css and "img/big.png" not in css
    assert by_original["img/big.png"]["final"] in html and "img/big.png" not in html
    assert by_original["css/app.css"]["final"] in html and "css/app.css" not in html
    pages = {PurePosixPath("index.html"): html, PurePosixPath(by_original["css/app.css"]["final"]): css}
    checked = 0
    for page, text in pages.items():
        refs = re.findall(r"(?:src|href)=\"?([^\"\s>]+)", text) + re.findall(r'url\("?([^\")\s]+)', text)
        for ref in refs:
            if ref.startswith(("data:", "http:", "https:", "//")):
                continue
            target = posixpath.normpath(posixpath.join(str(page.parent), unquote(ref)))
            assert (out / target).is_file(), f"{page}: {ref}"
            checked += 1
    assert checked == 3, f"expected the two hashed references plus the stylesheet link, saw {checked}"


def _tree(root):
    """Every file of a build tree as {posix relative path: bytes}."""
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in sorted(root.rglob("*")) if p.is_file()}


def test_manifest_is_deterministic(site_dir, tmp_path):
    first, second = tmp_path / "a.json", tmp_path / "b.json"
    out1, out2 = tmp_path / "out1", tmp_path / "out2"
    run([site_dir, "-o", out1, "--hash", "--manifest", first])
    run([site_dir, "-o", out2, "--hash", "--manifest", second])
    assert first.read_bytes() == second.read_bytes()

    # Two identical builds must also ship identical bytes everywhere else, the precompressed
    # sidecars included: a wall-clock gzip mtime or a drifting brotli call would show up here.
    tree1, tree2 = _tree(out1), _tree(out2)
    for suffix in (".gz", ".br"):
        emitted = [name for name in tree1 if name.endswith(suffix)]
        # Non-vacuity: the comparison below is worthless unless both sidecar kinds were written.
        assert emitted, f"no {suffix} sidecars were built: {sorted(tree1)}"
        if suffix == ".gz":
            # The gzip header is 1f 8b 08, then a 4-byte mtime that must stay pinned to zero. Two
            # runs inside one second would compare equal even with the pin removed, so read it.
            assert {tree1[name][4:8] for name in emitted} == {b"\x00\x00\x00\x00"}, emitted
    assert tree1.keys() == tree2.keys()
    assert sorted(name for name in tree1 if tree1[name] != tree2[name]) == []


def test_manifest_entries_are_sorted_by_original_path(site_dir, tmp_path):
    manifest = tmp_path / "assets.json"
    run([site_dir, "-o", tmp_path / "out", "--hash", "--manifest", manifest])
    originals = [entry["original"] for entry in json.loads(manifest.read_text())["assets"]]
    assert originals == sorted(originals)


def test_manifest_without_hashing_lists_every_asset_as_unhashed(tmp_path):
    site = tmp_path / "site"
    (site / "css").mkdir(parents=True)
    (site / "index.html").write_text('<link href="css/a.css" rel="stylesheet">')
    (site / "css" / "a.css").write_text("body{color:red}")
    manifest = tmp_path / "assets.json"
    run([site, "-o", tmp_path / "out", "--manifest", manifest])
    entries = json.loads(manifest.read_text())["assets"]
    assert entries and all(entry["hashed"] is False for entry in entries)
    assert all(entry["final"] == entry["original"] for entry in entries)
    assert all(entry["reason"] == "hashing not enabled" for entry in entries)


def test_hashed_manifest_publishes_a_non_utf8_asset_it_could_not_rewrite(tmp_path):
    """A shipped hashable file the hash pass kept aside must still appear, or verification skips it.

    Non-UTF-8 CSS/JS is copied unchanged rather than decoded, so it never reaches the hash pass and
    used to be absent from a `--hash` manifest. Inspector verifies exactly the entries it is given,
    so the missing entry meant a shipped file was never checked.
    """
    site = tmp_path / "site"
    (site / "js").mkdir(parents=True)
    (site / "index.html").write_text('<script src="js/latin.js"></script>')
    raw = "var s = 'caf\xe9';".encode("latin-1")
    (site / "js" / "latin.js").write_bytes(raw)
    manifest, out = tmp_path / "assets.json", tmp_path / "out"
    run([site, "-o", out, "--hash", "--manifest", manifest])
    entries = json.loads(manifest.read_text())["assets"]
    assert [entry["original"] for entry in entries] == sorted(entry["original"] for entry in entries)
    latin = {entry["original"]: entry for entry in entries}["js/latin.js"]
    assert latin["final"] == "js/latin.js" and latin["hashed"] is False and latin["reason"]
    assert latin["type"] == "text/javascript"
    shipped = (out / "js" / "latin.js").read_bytes()
    assert shipped == raw
    assert latin["sha256"] == hashlib.sha256(shipped).hexdigest()


def test_manifest_is_written_for_dry_run_but_no_output(site_dir, tmp_path):
    manifest, out = tmp_path / "assets.json", tmp_path / "out"
    run([site_dir, "-o", out, "--hash", "--dry-run", "--manifest", manifest])
    assert not out.exists()
    data = json.loads(manifest.read_text())
    assert data["dry_run"] is True and data["assets"]


def test_manifest_inside_the_output_directory_is_rejected(site_dir, tmp_path):
    with pytest.raises(BuildError, match="inside the output"):
        build(site_dir, tmp_path / "out", manifest_path=tmp_path / "out" / "manifest.json")


def test_manifest_reports_the_hash_skipped_reason_in_the_report(site_dir, tmp_path):
    manifest, report = tmp_path / "m.json", tmp_path / "r.json"
    run([site_dir, "-o", tmp_path / "out", "--hash", "--manifest", manifest, "--report", report])
    data = json.loads(report.read_text())
    assert data["manifest"] == str(manifest)
    assert data["transformations"]["hashed_skipped"] == len(data["diagnostics"]["unrewritten_assets"])
