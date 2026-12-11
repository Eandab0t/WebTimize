"""Upper-case extensions must be handled exactly like their lower-case spelling.

Windows file systems ignore case, so a site can hold INDEX.HTML and STYLE.CSS. A case-sensitive
pipeline left the page unminified and invisible to the hash rewrite, so --hash renamed the assets
and shipped a page that still pointed at the old names (issue #2).
"""
import io

from PIL import Image

from webtim.build import build


def _png() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), (10, 20, 30)).save(buffer, "PNG")
    return buffer.getvalue()


def test_an_upper_case_page_is_minified_and_its_references_are_rewritten(tmp_path):
    site = tmp_path / "site"
    (site / "img").mkdir(parents=True)
    (site / "INDEX.HTML").write_text(
        '<!doctype html><html><head><link rel="stylesheet" href="style.css"></head>'
        '<body><h1>Hello</h1><img src="img/logo.png" alt=""></body></html>')
    (site / "style.css").write_text("h1 { color: #444444 }\n")
    (site / "img" / "logo.png").write_bytes(_png())
    out = tmp_path / "out"

    report = build(site, out, hash_names=True)

    assert report["status"] == "ok"
    page = (out / "INDEX.HTML").read_text()
    hashed_css = next(p for p in out.iterdir() if p.suffix == ".css")
    hashed_png = next(p for p in (out / "img").iterdir() if p.suffix == ".png")
    assert hashed_css.name != "style.css"
    assert hashed_png.name != "logo.png"
    assert hashed_css.name in page
    assert hashed_png.name in page
    assert "style.css" not in page
    assert "img/logo.png" not in page


def test_a_site_of_only_upper_case_files_is_built(tmp_path):
    site = tmp_path / "site"
    site.mkdir()
    (site / "INDEX.HTML").write_text("<!doctype html><html><body><h1>Hello</h1></body></html>")
    (site / "STYLE.CSS").write_text("h1 { color: #444444 }\n")
    out = tmp_path / "out"

    report = build(site, out)

    assert report["status"] == "ok", report["status"]
    assert (out / "INDEX.HTML").is_file()
    assert (out / "STYLE.CSS").is_file()
    transforms = report["transformations"]
    assert transforms["minified"] + transforms["minified_unchanged"] == 2
