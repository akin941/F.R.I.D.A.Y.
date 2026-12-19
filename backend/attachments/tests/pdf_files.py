"""PDF files built in the test: no download, and no PDF library."""

import zlib


def _stream(body, extra=b""):
    return b"<<" + extra + b"/Length %d>>stream\n" % len(body) + body + b"\nendstream"


def assemble(objects, trailer=b""):
    """A PDF with a correct cross-reference table; object 1 is the catalog."""
    out = b"%PDF-1.7\n"
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    table = b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    size = len(objects) + 1
    return (
        out
        + b"xref\n0 %d\n0000000000 65535 f \n" % size
        + table
        + b"trailer\n<</Size %d/Root 1 0 R" % size
        + trailer
        + b">>\nstartxref\n%d\n%%%%EOF\n" % len(out)
    )


def make_pdf(*pages, trailer=b""):
    """One page per string. The font maps its one-byte codes to Unicode in a
    /ToUnicode table, so any characters work (at most 255 different ones)."""
    codes = {char: code for code, char in enumerate(sorted(set("".join(pages))), 1)}
    rows = "\n".join(
        f"<{code:02x}> <{char.encode('utf-16-be').hex()}>" for char, code in codes.items()
    )
    cmap = (
        "/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n"
        "1 begincodespacerange\n<00> <ff>\nendcodespacerange\n"
        f"{len(codes)} beginbfchar\n{rows}\nendbfchar\nendcmap\nend\nend"
    ).encode()
    contents = [
        b"BT /F 12 Tf 20 700 Td <" + bytes(codes[c] for c in page).hex().encode() + b"> Tj ET"
        if page
        else b""
        for page in pages
    ]
    return pdf_of_contents(*contents, cmap=cmap, trailer=trailer)


def pdf_of_contents(*contents, cmap=b"", trailer=b""):
    """One page per content stream."""
    kids = b" ".join(b"%d 0 R" % (5 + 2 * index) for index in range(len(contents)))
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[" + kids + b"]/Count %d>>" % len(contents),
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica/ToUnicode 4 0 R>>",
        _stream(cmap),
    ]
    for index, content in enumerate(contents):
        objects.append(
            b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 600 800]"
            b"/Resources<</Font<</F 3 0 R>>>>/Contents %d 0 R>>" % (6 + 2 * index)
        )
        objects.append(_stream(zlib.compress(content), b"/Filter/FlateDecode"))
    return assemble(objects, trailer)


def encrypted_pdf(algorithm):
    """A file that declares encryption: RC4, or AES-256 (which pypdf could not
    even try without `cryptography`)."""
    secret = {"rc4": b"/V 2/R 3/Length 128", "aes": b"/V 5/R 6/Length 256"}[algorithm]
    entry = b"/Encrypt<</Filter/Standard" + secret + b"/P -4/O<" + b"00" * 48
    return make_pdf("gizli", trailer=entry + b">/U<" + b"00" * 48 + b">>>/ID[<00><00>]")
