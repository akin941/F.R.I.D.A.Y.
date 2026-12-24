"""Phase 7b D7 (ADR-027 decision 4): the stdlib input grammar --
`ai_core.images.sanitize_input` (whitelist rewrite) and `inspect_input`
(the same walk in verify mode).

The corpus is built in the test: PNGs with `images.make_png` plus
hand-written chunks, JPEGs by splicing hand-written segments into two
committed fixtures made on this machine with macOS ImageIO (a 48 x 40
baseline and a progressive JPEG, each carrying a JFIF APP0, an EXIF APP1
and a Photoshop APP13 -- `fixtures/vision_baseline.jpg`,
`fixtures/vision_progressive.jpg`; no download). No database, no
network."""

import struct
import zlib
from pathlib import Path

import pytest

from ai_core import images
from ai_core.images import InvalidImage, inspect_input, sanitize_input

FIXTURES = Path(__file__).parent / "fixtures"
BASELINE = (FIXTURES / "vision_baseline.jpg").read_bytes()
PROGRESSIVE = (FIXTURES / "vision_progressive.jpg").read_bytes()
ZIP_TAIL = b"PK\x03\x04" + b"\x00" * 26 + b"payload"


def reason_of(call, data):
    with pytest.raises(InvalidImage) as caught:
        call(data)
    assert caught.value.reason in images.REASONS
    return caught.value.reason


# --- PNG helpers ---------------------------------------------------------


def chunk(kind, body):
    return (
        struct.pack(">I", len(body))
        + kind
        + body
        + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
    )


def png_chunks(data):
    """[(type, raw chunk bytes)] of a PNG."""
    out, offset = [], 8
    while offset < len(data):
        (length,) = struct.unpack(">I", data[offset : offset + 4])
        end = offset + 12 + length
        out.append((data[offset + 4 : offset + 8], data[offset:end]))
        offset = end
    return out


BASE_PNG = images.make_png(64, 48, (200, 100, 50))
_IHDR, _IDAT, _IEND = (raw for _, raw in png_chunks(BASE_PNG))
SIGNATURE = BASE_PNG[:8]


def png(*before_idat, after_idat=(), idat=None, ihdr=None):
    return (
        SIGNATURE
        + (ihdr or _IHDR)
        + b"".join(before_idat)
        + (idat or _IDAT)
        + b"".join(after_idat)
        + _IEND
    )


def ihdr(width=64, height=48, depth=8, colour=2, compression=0, filtering=0, interlace=0):
    return chunk(
        b"IHDR",
        struct.pack(">IIBBBBB", width, height, depth, colour, compression, filtering, interlace),
    )


# --- JPEG helpers --------------------------------------------------------


def seg(marker, body=b""):
    return bytes([0xFF, marker]) + struct.pack(">H", len(body) + 2) + body


def jpeg_segments(data):
    """[(marker, start, end)] of the header segments up to the first SOS."""
    out, pos = [], 2
    while True:
        marker = data[pos + 1]
        (length,) = struct.unpack(">H", data[pos + 2 : pos + 4])
        out.append((marker, pos, pos + 2 + length))
        if marker == 0xDA:
            return out
        pos += 2 + length


def strip_segments(data, markers):
    """`data` with every header segment whose marker is in `markers` cut."""
    out, last = [], 0
    for marker, start, end in jpeg_segments(data):
        if marker in markers:
            out.append(data[last:start])
            last = end
    out.append(data[last:])
    return b"".join(out)


CLEAN_JPEG = strip_segments(BASELINE, {0xE1, 0xED})
JFIF_END = 2 + 18  # SOI + the 16-byte-body JFIF APP0 (FFE0 0010 ...)


def after_jfif(*segments, base=CLEAN_JPEG):
    return base[:JFIF_END] + b"".join(segments) + base[JFIF_END:]


def before_sos(*segments, base=CLEAN_JPEG):
    sos = next(start for marker, start, _ in jpeg_segments(base) if marker == 0xDA)
    return base[:sos] + b"".join(segments) + base[sos:]


def sof_segment(base=CLEAN_JPEG):
    marker, start, end = next(s for s in jpeg_segments(base) if s[0] in (0xC0, 0xC1, 0xC2))
    return base[start:end]


GPS_EXIF = seg(
    0xE1,
    b"Exif\x00\x00MM\x00*\x00\x00\x00\x08\x00\x01\x88\x25\x00\x04\x00\x00\x00\x01"
    b"\x00\x00\x00\x1a\x00\x00\x00\x00GPS 41.0082N 28.9784E",
)
XMP = seg(
    0xE1,
    b"http://ns.adobe.com/xap/1.0/\x00<x:xmpmeta><rdf:Description "
    b"photoshop:City='Istanbul'/></x:xmpmeta>",
)
ICC = seg(0xE2, b"ICC_PROFILE\x00\x01\x01" + b"\x00" * 128)
COM_SCRIPT = seg(0xFE, b"<script>alert(1)</script>")
IPTC = seg(0xED, b"Photoshop 3.0\x008BIM\x04\x04\x00\x00\x00\x00\x00\x00")
JFXX = seg(0xE0, b"JFXX\x00\x10" + b"\xff\xd8\xff\xd9")
ADOBE_OK = seg(0xEE, b"Adobe\x00\x64\x00\x00\x00\x00\x01")  # length 14
ADOBE_LONG = seg(0xEE, b"Adobe\x00\x64\x00\x00\x00\x00\x01\x00")  # length 15
APP14_OTHER = seg(0xEE, b"NotAdobe-data")


def jfif_with_thumbnail():
    thumbnail = b"THUMBNAILRGB"  # 2 x 2 RGB, recognisable bytes
    body = b"JFIF\x00\x01\x02\x01\x00\x48\x00\x48\x02\x02" + thumbnail
    return seg(0xE0, body)


# --- the real fixtures ---------------------------------------------------


@pytest.mark.parametrize("raw", [BASELINE, PROGRESSIVE], ids=["baseline", "progressive"])
def test_real_jpegs_round_trip_with_only_metadata_removed(raw):
    clean, info = sanitize_input(raw)
    assert clean == strip_segments(raw, {0xE1, 0xED})  # EXIF APP1 + Photoshop APP13 gone
    assert len(raw) - len(clean) > 0
    assert (info.content_type, info.width, info.height, info.size) == (
        images.JPEG,
        48,
        40,
        len(clean),
    )
    # The scan data is untouched: everything from the first SOS on.
    first_sos = raw.index(b"\xff\xda")
    assert clean.endswith(raw[first_sos:])
    assert inspect_input(clean) == info
    # The raw upload still carries metadata: the verify walk refuses it.
    assert reason_of(inspect_input, raw) == images.MALFORMED


def test_progressive_fixture_has_many_scans_and_a_dht_between_them():
    assert PROGRESSIVE.count(b"\xff\xda") > 5
    assert sanitize_input(PROGRESSIVE)[1].width == 48


# --- JPEG: dropped, rewritten, kept ---------------------------------------


@pytest.mark.parametrize(
    "segment",
    [GPS_EXIF, XMP, ICC, COM_SCRIPT, IPTC, JFXX, APP14_OTHER, seg(0xEF, b"app15")],
    ids=["gps-exif", "xmp", "icc-app2", "com-script", "iptc-app13", "jfxx", "app14-other", "app15"],
)
def test_jpeg_metadata_is_dropped(segment):
    data = after_jfif(segment)
    clean, _ = sanitize_input(data)
    assert clean == CLEAN_JPEG
    assert segment not in clean
    assert reason_of(inspect_input, data) == images.MALFORMED


def test_a_com_holding_script_never_survives():
    clean, _ = sanitize_input(after_jfif(COM_SCRIPT))
    assert b"<script>" not in clean


def test_a_jfif_thumbnail_is_rewritten_to_sixteen_bytes():
    data = b"\xff\xd8" + jfif_with_thumbnail() + CLEAN_JPEG[JFIF_END:]
    clean, _ = sanitize_input(data)
    jfif = clean[2 : 2 + 18]
    assert jfif == b"\xff\xe0\x00\x10JFIF\x00\x01\x02\x01\x00\x48\x00\x48\x00\x00"
    assert clean[2 + 18 :] == CLEAN_JPEG[JFIF_END:]
    assert b"THUMBNAILRGB" not in clean
    assert reason_of(inspect_input, data) == images.MALFORMED


def test_a_short_or_second_jfif_app0_is_refused():
    assert reason_of(sanitize_input, after_jfif(seg(0xE0, b"JFIF\x00\x01"))) == images.MALFORMED
    second = seg(0xE0, b"JFIF\x00\x01\x01\x00\x00\x48\x00\x48\x00\x00")
    assert reason_of(sanitize_input, after_jfif(second)) == images.MALFORMED


def test_an_adobe_app14_of_length_14_is_kept_once():
    data = after_jfif(ADOBE_OK)
    clean, _ = sanitize_input(data)
    assert clean == data
    assert inspect_input(data).size == len(data)
    assert reason_of(sanitize_input, after_jfif(ADOBE_OK, ADOBE_OK)) == images.MALFORMED


def test_an_adobe_app14_of_the_wrong_length_is_refused():
    assert reason_of(sanitize_input, after_jfif(ADOBE_LONG)) == images.MALFORMED


def test_fill_bytes_before_a_marker_are_dropped_by_the_rewrite_only():
    data = CLEAN_JPEG[:JFIF_END] + b"\xff\xff" + CLEAN_JPEG[JFIF_END:]
    assert sanitize_input(data)[0] == CLEAN_JPEG
    assert reason_of(inspect_input, data) == images.MALFORMED


# --- JPEG: refused --------------------------------------------------------


def test_bytes_after_the_first_eoi_are_refused():
    second_image = CLEAN_JPEG
    for tail in (second_image, ZIP_TAIL, b"\x00"):
        data = CLEAN_JPEG + tail
        assert reason_of(sanitize_input, data) == images.MALFORMED
        assert reason_of(inspect_input, data) == images.MALFORMED


def test_the_old_last_two_bytes_rule_is_not_used():
    # A JPEG, its EOI, then a payload that itself ends in FFD9: the output
    # check `inspect` would pass it; the input walk stops at the first EOI.
    data = CLEAN_JPEG + ZIP_TAIL + b"\xff\xd9"
    assert reason_of(sanitize_input, data) == images.MALFORMED


def test_a_double_sof_is_refused():
    data = before_sos(sof_segment())
    assert reason_of(sanitize_input, data) == images.MALFORMED


@pytest.mark.parametrize(
    "marker",
    [0xDC, 0xDE, 0xDF, 0xCC, 0xC8, 0xF0, 0xFD, 0x01, 0xD8, 0x02, 0xBF],
    ids=["DNL", "DHP", "EXP", "DAC", "JPG", "JPG0", "JPG13", "TEM", "SOI", "RES02", "RESBF"],
)
def test_markers_outside_the_closed_list_are_refused(marker):
    data = after_jfif(seg(marker, b"\x00\x10"))
    assert reason_of(sanitize_input, data) == images.MALFORMED


def test_a_rst_marker_outside_a_scan_is_refused():
    data = CLEAN_JPEG[:JFIF_END] + b"\xff\xd0" + CLEAN_JPEG[JFIF_END:]
    assert reason_of(sanitize_input, data) == images.MALFORMED


@pytest.mark.parametrize("marker", [0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF])
def test_lossless_hierarchical_and_arithmetic_frames_are_unknown_type(marker):
    sof = sof_segment()
    data = CLEAN_JPEG.replace(sof, bytes([0xFF, marker]) + sof[2:], 1)
    assert reason_of(sanitize_input, data) == images.UNKNOWN_TYPE


def test_a_truncated_scan_is_truncated():
    assert reason_of(sanitize_input, CLEAN_JPEG[:-2]) == images.TRUNCATED
    assert reason_of(sanitize_input, CLEAN_JPEG[:-40]) == images.TRUNCATED


def test_a_scan_header_with_no_data_is_truncated():
    sos = next((s, e) for m, s, e in jpeg_segments(CLEAN_JPEG) if m == 0xDA)
    data = CLEAN_JPEG[: sos[1]] + b"\xff\xd9"
    assert reason_of(sanitize_input, data) == images.TRUNCATED


def test_eoi_before_any_scan_is_truncated():
    sos = next(s for m, s, _ in jpeg_segments(CLEAN_JPEG) if m == 0xDA)
    assert reason_of(sanitize_input, CLEAN_JPEG[:sos] + b"\xff\xd9") == images.TRUNCATED


def _first_sos(base=CLEAN_JPEG):
    return next((start, end) for marker, start, end in jpeg_segments(base) if marker == 0xDA)


def _with_sos(body, base=CLEAN_JPEG):
    start, end = _first_sos(base)
    return base[:start] + seg(0xDA, body) + base[end:]


def test_the_fixture_frames_and_scans_name_matching_components():
    sof = sof_segment()
    frame_components = sof[9]
    frame_ids = {sof[10 + 3 * i] for i in range(frame_components)}
    start, end = _first_sos()
    scan = CLEAN_JPEG[start + 4 : end]
    assert 1 <= scan[0] <= frame_components
    assert {scan[1 + 2 * i] for i in range(scan[0])} <= frame_ids


def test_a_scan_with_more_components_than_the_frame_is_refused():
    sof = sof_segment()
    frame_components = sof[9]
    ids = [sof[10 + 3 * i] for i in range(frame_components)]
    extra = max(ids) + 1
    count = frame_components + 1
    assert count <= 4  # a 3-component fixture; a fourth id the frame lacks
    body = bytes([count]) + b"".join(bytes([cid, 0x00]) for cid in [*ids, extra]) + b"\x00\x3f\x00"
    assert reason_of(sanitize_input, _with_sos(body)) == images.MALFORMED
    assert reason_of(inspect_input, _with_sos(body)) == images.MALFORMED


def test_a_scan_naming_a_component_the_frame_lacks_is_refused():
    sof = sof_segment()
    ids = [sof[10 + 3 * i] for i in range(sof[9])]
    body = bytes([1, max(ids) + 7, 0x00]) + b"\x00\x3f\x00"
    assert reason_of(sanitize_input, _with_sos(body)) == images.MALFORMED


def test_a_scan_naming_one_component_twice_is_refused():
    sof = sof_segment()
    first = sof[10]
    body = bytes([2, first, 0x00, first, 0x11]) + b"\x00\x3f\x00"
    assert reason_of(sanitize_input, _with_sos(body)) == images.MALFORMED


def test_a_frame_declaring_one_component_id_twice_is_refused():
    sof = sof_segment()
    if sof[9] < 2:
        pytest.skip("needs a multi-component frame")
    forged = bytearray(sof)
    forged[13] = forged[10]  # the second component's id := the first's
    data = CLEAN_JPEG.replace(sof, bytes(forged), 1)
    assert reason_of(sanitize_input, data) == images.MALFORMED


def test_a_scan_before_the_frame_header_is_refused():
    sof = sof_segment()
    data = CLEAN_JPEG.replace(sof, b"", 1)
    assert reason_of(sanitize_input, data) == images.MALFORMED


@pytest.mark.parametrize(
    "segment",
    [
        seg(0xDD, b"\x00\x03\x00"),  # DRI of length 5
        seg(0xDB, b"\x20" + b"\x01" * 64),  # DQT precision 2
        seg(0xDB, b"\x00" + b"\x01" * 10),  # DQT too short
        seg(0xC4, b"\x00" + b"\x00" * 15 + b"\x05" + b"\x01" * 2),  # DHT counts overrun
        seg(0xC4, b"\x25" + b"\x00" * 16),  # DHT table id 5
        seg(0xDB),  # empty DQT
    ],
)
def test_bounded_table_segments_are_checked(segment):
    assert reason_of(sanitize_input, after_jfif(segment)) == images.MALFORMED


def test_a_sof_with_height_zero_is_refused():
    sof = sof_segment()
    bad = sof[:5] + b"\x00\x00" + sof[7:]
    assert reason_of(sanitize_input, CLEAN_JPEG.replace(sof, bad, 1)) == images.MALFORMED


# --- PNG ------------------------------------------------------------------


@pytest.mark.parametrize(
    "kind",
    [b"tEXt", b"zTXt", b"iTXt", b"eXIf", b"tIME", b"iCCP", b"pHYs", b"sPLT", b"prVt", b"bKGD"],
)
def test_png_ancillary_metadata_is_dropped(kind):
    data = png(chunk(kind, b"Comment\x00<script>secret</script>"))
    clean, info = sanitize_input(data)
    assert clean == BASE_PNG
    assert (info.width, info.height) == (64, 48)
    assert reason_of(inspect_input, data) == images.MALFORMED


def test_png_metadata_after_the_image_data_is_dropped_too():
    data = png(after_idat=[chunk(b"tEXt", b"GPS\x0041N 28E")])
    assert sanitize_input(data)[0] == BASE_PNG


@pytest.mark.parametrize(
    "kept",
    [
        chunk(b"gAMA", b"\x00\x00\xb1\x8f"),
        chunk(b"cHRM", b"\x00" * 32),
        chunk(b"sRGB", b"\x00"),
        chunk(b"tRNS", b"\x00" * 6),
        chunk(b"PLTE", b"\x00\x00\x00\xff\xff\xff"),
    ],
    ids=["gAMA", "cHRM", "sRGB", "tRNS", "PLTE"],
)
def test_png_named_chunks_are_kept_byte_for_byte(kept):
    data = png(kept)
    clean, _ = sanitize_input(data)
    assert clean == data
    assert inspect_input(data).size == len(data)


@pytest.mark.parametrize(
    "bad",
    [
        chunk(b"gAMA", b"\x00\x00\xb1"),
        chunk(b"gAMA", b"\x00\x00\xb1\x8f\x00"),
        chunk(b"cHRM", b"\x00" * 31),
        chunk(b"sRGB", b"\x00\x00"),
        chunk(b"sRGB", b"\x04"),
        chunk(b"tRNS", b"\x00" * 4),
        chunk(b"PLTE", b"\x00\x00"),
        chunk(b"PLTE", b"\x00" * 771),
    ],
    ids=[
        "gAMA-3",
        "gAMA-5",
        "cHRM-31",
        "sRGB-2",
        "sRGB-value",
        "tRNS-rgb-4",
        "PLTE-2",
        "PLTE-771",
    ],
)
def test_png_wrong_length_chunks_are_refused(bad):
    assert reason_of(sanitize_input, png(bad)) == images.MALFORMED


def test_png_trns_rules_per_colour_type():
    grey = ihdr(colour=0)
    assert sanitize_input(png(chunk(b"tRNS", b"\x00\x01"), ihdr=grey, idat=_grey_idat()))
    rgba = ihdr(colour=6)
    data = png(chunk(b"tRNS", b"\x00" * 6), ihdr=rgba, idat=_IDAT)
    assert reason_of(sanitize_input, data) == images.MALFORMED


def _grey_idat():
    raw = b"".join(b"\x00" + b"\x80" * 64 for _ in range(48))
    return chunk(b"IDAT", zlib.compress(raw))


def test_a_palette_on_a_greyscale_png_is_refused():
    data = png(chunk(b"PLTE", b"\x00\x00\x00"), ihdr=ihdr(colour=0), idat=_grey_idat())
    assert reason_of(sanitize_input, data) == images.MALFORMED


def test_a_palette_image_needs_its_palette_first():
    data = png(ihdr=ihdr(colour=3), idat=_grey_idat())
    assert reason_of(sanitize_input, data) == images.MALFORMED


def test_two_gama_chunks_are_refused():
    gama = chunk(b"gAMA", b"\x00\x00\xb1\x8f")
    assert reason_of(sanitize_input, png(gama, gama)) == images.MALFORMED


def test_a_kept_chunk_after_the_image_data_is_refused():
    data = png(after_idat=[chunk(b"gAMA", b"\x00\x00\xb1\x8f")])
    assert reason_of(sanitize_input, data) == images.MALFORMED


def test_a_trailing_zip_after_iend_is_refused():
    assert reason_of(sanitize_input, BASE_PNG + ZIP_TAIL) == images.MALFORMED
    assert reason_of(inspect_input, BASE_PNG + ZIP_TAIL) == images.MALFORMED


def test_an_unknown_critical_chunk_is_refused():
    assert reason_of(sanitize_input, png(chunk(b"ABCD", b"x"))) == images.MALFORMED
    assert reason_of(sanitize_input, png(chunk(b"IHDR", _IHDR[8:-4]))) == images.MALFORMED


@pytest.mark.parametrize("kind", [b"acTL", b"fcTL", b"fdAT"])
def test_an_apng_is_animated(kind):
    assert reason_of(sanitize_input, png(chunk(kind, b"\x00" * 8))) == images.ANIMATED


def test_idat_chunks_must_be_consecutive():
    data = png(after_idat=[chunk(b"tEXt", b"a\x00b"), _IDAT])
    assert reason_of(sanitize_input, data) == images.MALFORMED


def test_png_structure_errors():
    bad_crc = BASE_PNG[:-5] + bytes([BASE_PNG[-5] ^ 1]) + BASE_PNG[-4:]
    assert reason_of(sanitize_input, bad_crc) == images.MALFORMED
    assert reason_of(sanitize_input, BASE_PNG[:-12]) == images.TRUNCATED  # no IEND
    assert reason_of(sanitize_input, BASE_PNG[:40]) == images.TRUNCATED
    no_data = SIGNATURE + _IHDR + chunk(b"IDAT", b"") + _IEND
    assert reason_of(sanitize_input, no_data) == images.TRUNCATED
    for header in (
        ihdr(depth=3),
        ihdr(colour=5),
        ihdr(compression=1),
        ihdr(filtering=1),
        ihdr(interlace=2),
        ihdr(width=0),
    ):
        assert reason_of(sanitize_input, png(ihdr=header)) == images.MALFORMED
    bad_type = SIGNATURE + _IHDR + chunk(b"ID@T", b"x") + _IDAT + _IEND
    assert reason_of(sanitize_input, bad_type) == images.MALFORMED


# --- limits and types -----------------------------------------------------


def test_dimensions():
    assert reason_of(sanitize_input, images.make_png(1, 1)) == images.DIMENSIONS
    assert reason_of(sanitize_input, images.make_png(9000, 32)) == images.DIMENSIONS
    assert sanitize_input(images.make_png(32, 32))[1].width == 32


def test_the_pixel_cap(settings):
    settings.AI_VISION_MAX_PIXELS = 64 * 47
    assert reason_of(sanitize_input, BASE_PNG) == images.DIMENSIONS


def test_the_byte_cap(settings):
    settings.AI_VISION_MAX_BYTES = 100
    assert reason_of(sanitize_input, CLEAN_JPEG) == images.TOO_LARGE
    assert reason_of(inspect_input, CLEAN_JPEG) == images.TOO_LARGE


def test_only_png_and_jpeg():
    webp = b"RIFF" + struct.pack("<I", 22) + b"WEBPVP8L" + b"\x00" * 18
    for data in (webp, b"GIF89a" + b"\x00" * 40, b"<svg></svg>", b"%PDF-1.7"):
        assert reason_of(sanitize_input, data) == images.UNKNOWN_TYPE
        assert reason_of(inspect_input, data) == images.UNKNOWN_TYPE
    assert reason_of(sanitize_input, b"") == images.EMPTY
    assert reason_of(sanitize_input, "not bytes") == images.MALFORMED


# --- idempotence ----------------------------------------------------------

ACCEPTED_CORPUS = [
    BASELINE,
    PROGRESSIVE,
    after_jfif(GPS_EXIF, XMP, ICC, COM_SCRIPT, IPTC, JFXX, ADOBE_OK),
    b"\xff\xd8" + jfif_with_thumbnail() + CLEAN_JPEG[JFIF_END:],
    png(chunk(b"tEXt", b"a\x00b"), chunk(b"gAMA", b"\x00\x00\xb1\x8f"), chunk(b"iCCP", b"p")),
    png(after_idat=[chunk(b"zTXt", b"k\x00\x00x")]),
    BASE_PNG,
]


@pytest.mark.parametrize("data", ACCEPTED_CORPUS)
def test_sanitize_is_idempotent_and_its_output_passes_the_verify_walk(data):
    clean, info = sanitize_input(data)
    again, info_again = sanitize_input(clean)
    assert again == clean
    assert info_again == info
    assert inspect_input(clean) == info


def test_the_output_check_inspect_is_unchanged():
    # `inspect` (provider output) still uses the old last-two-bytes rule;
    # 7b leaves it as it was (brief D7).
    assert images.inspect(images.make_png(512, 512)).width == 512
