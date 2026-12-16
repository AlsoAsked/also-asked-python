"""The PEP 740 signing script's API wiring, tested without network or real signatures."""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

_MISSING = [
    name for name in ("pypi_attestations", "sigstore") if importlib.util.find_spec(name) is None
]
if _MISSING:
    if os.environ.get("ALSOASKED_REQUIRE_RELEASE") == "1":
        msg = f"the release dependency group is missing {', '.join(_MISSING)}"
        raise RuntimeError(msg)
    pytest.skip(
        f"install the release dependency group: missing {', '.join(_MISSING)}",
        allow_module_level=True,
    )

if TYPE_CHECKING:
    from types import ModuleType

ROOT = Path(__file__).resolve().parents[1]


def load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "sign_attestations", ROOT / "release" / "sign_attestations.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class FakeAttestation:
    def model_dump_json(self) -> str:
        return '{"signed": true}'


class FakeSigner:
    def __init__(self) -> None:
        self.calls: list[tuple[object, object]] = []


class FakeSignerContext:
    def __init__(self) -> None:
        self.signer = FakeSigner()

    def __enter__(self) -> FakeSigner:
        return self.signer

    def __exit__(self, *args: object) -> None:
        return None


class FakeSigningContext:
    def __init__(self) -> None:
        self.identity: object | None = None

    def signer(self, identity: object, *, cache: bool) -> FakeSignerContext:
        assert cache is True
        self.identity = identity
        return FakeSignerContext()


@pytest.fixture
def fake_signing(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {}
    script = load_script()
    monkeypatch.setattr(script, "github_oidc_token", lambda: "header.payload.signature")
    monkeypatch.setattr(script, "IdentityToken", lambda raw: ("identity", raw))
    monkeypatch.setattr(
        script, "Distribution", type("D", (), {"from_file": staticmethod(lambda p: ("dist", p))})
    )
    monkeypatch.setattr(
        script,
        "Attestation",
        type(
            "A",
            (),
            {"sign": staticmethod(lambda _signer, _dist: FakeAttestation())},
        ),
    )
    trust = type("T", (), {"force_tlog_version": 0})()
    state["trust"] = trust
    monkeypatch.setattr(
        script, "ClientTrustConfig", type("C", (), {"production": staticmethod(lambda: trust)})
    )
    context = FakeSigningContext()
    state["context"] = context
    monkeypatch.setattr(
        script,
        "SigningContext",
        type("S", (), {"from_trust_config": staticmethod(lambda _trust_config: context)}),
    )
    state["script"] = script
    return state


def test_sign_writes_attestation_for_each_dist(
    tmp_path: Path, fake_signing: dict[str, Any]
) -> None:
    wheel = tmp_path / "alsoasked-1.0.0b1-py3-none-any.whl"
    sdist = tmp_path / "alsoasked-1.0.0b1.tar.gz"
    wheel.write_bytes(b"wheel")
    sdist.write_bytes(b"sdist")
    script = fake_signing["script"]
    count = script.sign(tmp_path)
    assert count == 2
    assert (tmp_path / f"{wheel.name}.publish.attestation").read_text() == '{"signed": true}'
    assert (tmp_path / f"{sdist.name}.publish.attestation").read_text() == '{"signed": true}'
    assert fake_signing["trust"].force_tlog_version == 1
    assert fake_signing["context"].identity == ("identity", "header.payload.signature")


def test_sign_refuses_empty_dist(tmp_path: Path, fake_signing: dict[str, Any]) -> None:
    script = fake_signing["script"]
    with pytest.raises(RuntimeError, match="holds no distributions"):
        script.sign(tmp_path)
