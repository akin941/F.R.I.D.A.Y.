"""Phase 22 branch 1 fixtures: the owner and their personal workspace (with
an admin and a member in it), another user, a firm, every principal of the
permission matrix, and files built in the test (no download)."""

import os
import struct
import zlib

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APIClient

from accounts.models import PersonalAccessToken, User
from accounts.services import register_user
from accounts.tests.node_voice_helpers import bearer, make_pat, mint_token, pair_node
from ai_core import images
from attachments import services
from core.channels import CHANNEL_WEB
from workspaces.models import Workspace, WorkspaceMember

PASSWORD = "Str0ngDevPass!42"
BASE = "/api/v1/attachments"
MARKER = "CANARY-GPS-41.0082N"


def png_chunk(kind, body):
    crc = struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
    return struct.pack(">I", len(body)) + kind + body + crc


def clean_png(width=64, height=48):
    return images.make_png(width, height, (10, 20, 30))


def png_with_text(text=MARKER):
    base = clean_png()
    return base[:-12] + png_chunk(b"tEXt", b"Comment\x00" + text.encode()) + base[-12:]


def big_png(size):
    """A structurally valid PNG of about `size` bytes (never decoded)."""
    header = struct.pack(">IIBBBBB", 1200, 1000, 8, 2, 0, 0, 0)
    chunks = ((b"IHDR", header), (b"IDAT", os.urandom(size)), (b"IEND", b""))
    return b"\x89PNG\r\n\x1a\n" + b"".join(png_chunk(*chunk) for chunk in chunks)


def jpeg_with_exif(text=MARKER):
    """A structurally valid JPEG with an Exif segment and a comment."""

    def segment(marker, body):
        return bytes([0xFF, marker]) + struct.pack(">H", len(body) + 2) + body

    return (
        b"\xff\xd8"
        + segment(0xE0, b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00")
        + segment(0xE1, b"Exif\x00\x00" + text.encode())
        + segment(0xFE, text.encode())
        + segment(0xDB, b"\x00" + b"\x10" * 64)
        + segment(0xC0, struct.pack(">BHHB", 8, 48, 64, 1) + b"\x01\x11\x00")
        + segment(0xC4, b"\x00" + b"\x01" + b"\x00" * 15 + b"\x00")
        + segment(0xC4, b"\x10" + b"\x01" + b"\x00" * 15 + b"\x00")
        + segment(0xDA, b"\x01\x01\x00\x00\x3f\x00")
        + b"\x12\x34\x56\xff\xd9"
    )


def upload(client, workspace, data, name="picture.png", content_type="image/png", field="file"):
    return client.post(
        f"{BASE}?workspace={workspace.pk}",
        {field: SimpleUploadedFile(name, data, content_type=content_type)},
        format="multipart",
    )


def add(owner, workspace, data=None, name="picture.png", declared_type="image/png"):
    return services.add_upload(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        data=clean_png() if data is None else data,
        filename=name,
        declared_type=declared_type,
    )


def add_text(owner, workspace, text="Merhaba", name="not.txt", declared_type="text/plain"):
    return add(owner, workspace, text.encode(), name=name, declared_type=declared_type)


def trash(owner, row):
    return services.trash_attachment(attachment=row, actor=owner, channel=CHANNEL_WEB)


@pytest.fixture
def owner(db):
    user = register_user(email="owner@test.dev", password=PASSWORD, name="Owner")
    user.is_owner = True
    user.save()
    return user


@pytest.fixture
def workspace(owner):
    return Workspace.objects.get(owner=owner, type=Workspace.Type.PERSONAL)


@pytest.fixture
def other(db):
    return register_user(email="other@test.dev", password=PASSWORD, name="Other")


@pytest.fixture
def other_workspace(other):
    return Workspace.objects.get(owner=other, type=Workspace.Type.PERSONAL)


@pytest.fixture
def firm(owner):
    firm = Workspace.objects.create(name="Acme", type=Workspace.Type.COMPANY, owner=owner)
    WorkspaceMember.objects.create(workspace=firm, user=owner, role=WorkspaceMember.Role.OWNER)
    return firm


@pytest.fixture
def principals(owner, workspace, other, web_client):
    _, secret = pair_node(owner)
    voice = mint_token(secret)

    def colleague(role):
        user = register_user(email=f"{role}@test.dev", password=PASSWORD, name=role)
        WorkspaceMember.objects.create(workspace=workspace, user=user, role=role)
        return web_client(user)

    def agent():
        user = User.objects.create_user(email="agent@test.dev", is_agent=True)
        WorkspaceMember.objects.create(
            workspace=workspace, user=user, role=WorkspaceMember.Role.ADMIN
        )
        return web_client(user)

    makers = {
        "owner-web": lambda: web_client(owner),
        "node-secret": lambda: bearer(secret),
        "node-voice": lambda: bearer(voice),
        "stranger": lambda: web_client(other),
        "workspace-admin": lambda: colleague(WorkspaceMember.Role.ADMIN),
        "workspace-member": lambda: colleague(WorkspaceMember.Role.MEMBER),
        "agent": agent,
        "anonymous": APIClient,
    }

    def make(principal):
        if principal.startswith("owner-pat-"):
            kind = principal.removeprefix("owner-pat-")
            return bearer(make_pat(owner, workspace, kind)[0])
        return makers[principal]()

    return make


# A PAT, node or voice credential is refused by authentication itself (these
# routes accept only a device session), so it is a 401 like on every
# owner-only route, not the 403 of a known but unauthorised person.
MATRIX = [
    ("owner-web", 200),
    ("anonymous", 401),
    ("workspace-member", 403),
    ("workspace-admin", 403),
    ("stranger", 403),
    ("agent", 403),
    ("owner-pat-" + PersonalAccessToken.Kind.CLI, 401),
    ("owner-pat-" + PersonalAccessToken.Kind.OPENAI, 401),
    ("owner-pat-" + PersonalAccessToken.Kind.HOOK, 401),
    ("owner-pat-" + PersonalAccessToken.Kind.MCP, 401),
    ("node-secret", 401),
    ("node-voice", 401),
]
