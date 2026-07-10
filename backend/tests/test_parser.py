"""Unit tests for `app.parser.extract` (T8) — this task's acceptance IS
these tests (ARCH §2 parser is leaf/pure, so unit tests are the whole
drive: no DB, no network, no subprocess anywhere in this file).
"""

from __future__ import annotations

from app.parser.extract import extract_configs
from app.parser.models import compute_identity

# --- per-protocol parsing ------------------------------------------------


def test_extract_configs_parses_vmess_fields(vmess_uri: str) -> None:
    configs = extract_configs(vmess_uri)

    assert len(configs) == 1
    cfg = configs[0]
    assert cfg.protocol == "vmess"
    assert cfg.address == "vmess.example.com"
    assert cfg.port == 443
    assert cfg.remark == "US-Node-1"
    assert cfg.auth == "b831381d-6324-4d53-ad4f-8cda48b30811"
    assert cfg.transport == "ws"
    assert cfg.security == "tls"


def test_extract_configs_parses_vless_fields(vless_uri: str) -> None:
    configs = extract_configs(vless_uri)

    assert len(configs) == 1
    cfg = configs[0]
    assert cfg.protocol == "vless"
    assert cfg.address == "vless.example.com"
    assert cfg.port == 443
    assert cfg.remark == "US-Node-2"
    assert cfg.auth == "b831381d-6324-4d53-ad4f-8cda48b30811"
    assert cfg.transport == "ws"
    assert cfg.security == "tls"
    assert cfg.params["path"] == "/ray"
    assert cfg.params["sni"] == "vless.example.com"


def test_extract_configs_parses_trojan_fields(trojan_uri: str) -> None:
    configs = extract_configs(trojan_uri)

    assert len(configs) == 1
    cfg = configs[0]
    assert cfg.protocol == "trojan"
    assert cfg.address == "trojan.example.com"
    assert cfg.port == 443
    assert cfg.remark == "US-Node-3"
    assert cfg.auth == "Sup3rSecretPass"
    assert cfg.transport == "tcp"
    assert cfg.security == "tls"


def test_extract_configs_parses_ss_sip002_fields(ss_sip002_uri: str) -> None:
    configs = extract_configs(ss_sip002_uri)

    assert len(configs) == 1
    cfg = configs[0]
    assert cfg.protocol == "ss"
    assert cfg.address == "ss1.example.com"
    assert cfg.port == 8388
    assert cfg.remark == "US-Node-4"
    assert cfg.auth == "aes-256-gcm:Sup3rSecret"
    assert cfg.transport == "tcp"
    assert cfg.security == "none"


def test_extract_configs_parses_ss_legacy_fields(ss_legacy_uri: str) -> None:
    configs = extract_configs(ss_legacy_uri)

    assert len(configs) == 1
    cfg = configs[0]
    assert cfg.protocol == "ss"
    assert cfg.address == "ss1.example.com"
    assert cfg.port == 8388
    assert cfg.remark == "Legacy-Copy"
    assert cfg.auth == "aes-256-gcm:Sup3rSecret"


def test_extract_configs_keeps_unclassified_but_valid_combo(unclassified_vless_uri: str) -> None:
    """FR-10: an unusual/unrecognized transport+security combo (grpc +
    reality) is not discarded — kept with raw_uri verbatim, extra reality
    params passed through untouched.
    """
    configs = extract_configs(unclassified_vless_uri)

    assert len(configs) == 1
    cfg = configs[0]
    assert cfg.protocol == "vless"
    assert cfg.transport == "grpc"
    assert cfg.security == "reality"
    assert cfg.params["pbk"] == "abc123"
    assert cfg.params["fp"] == "chrome"
    assert cfg.raw_uri == unclassified_vless_uri


# --- corpus / subscription blob ------------------------------------------


def test_extract_configs_parses_mixed_corpus_to_expected_count(mixed_corpus_text: str) -> None:
    """A real-world-shaped multi-line dump: 4 valid links (vmess/vless/
    trojan/ss-SIP002) + 1 malformed link + noise text -> exactly 4 kept.
    """
    configs = extract_configs(mixed_corpus_text)

    assert len(configs) == 4
    assert {c.protocol for c in configs} == {"vmess", "vless", "trojan", "ss"}


def test_extract_configs_decodes_base64_subscription_blob(subscription_blob: str) -> None:
    """A base64 subscription blob (base64 of newline-joined links) decodes
    to the expected 5 configs, one per protocol/encoding variant.
    """
    configs = extract_configs(subscription_blob)

    assert len(configs) == 5
    protocols = [c.protocol for c in configs]
    assert protocols.count("vmess") == 1
    assert protocols.count("vless") == 1
    assert protocols.count("trojan") == 1
    assert protocols.count("ss") == 2


# --- malformed-link robustness --------------------------------------------


def test_extract_configs_skips_malformed_link_without_raising(malformed_vmess_uri: str) -> None:
    # Must not raise, and must not appear in the output.
    configs = extract_configs(malformed_vmess_uri)
    assert configs == []


def test_extract_configs_skips_malformed_link_mixed_into_blob(
    vmess_uri: str, malformed_vmess_uri: str
) -> None:
    text = f"{vmess_uri}\n{malformed_vmess_uri}\n"
    configs = extract_configs(text)

    assert len(configs) == 1
    assert configs[0].protocol == "vmess"


def test_extract_configs_skips_vless_missing_uuid() -> None:
    # No userinfo before '@' at all -> unparseable endpoint, must be skipped.
    configs = extract_configs("vless://@host.example.com:443?type=tcp#no-uuid")
    assert configs == []


def test_extract_configs_skips_ss_undecodable_credentials() -> None:
    configs = extract_configs("ss://not-valid-base64-@@@host.example.com:8388#bad")
    assert configs == []


def test_extract_configs_returns_empty_for_noise_only_text() -> None:
    configs = extract_configs("just a chatty message with no configs in it at all")
    assert configs == []


# --- identity stability ----------------------------------------------------


def test_identity_same_for_reordered_params_and_different_remark(
    vless_uri: str, vless_uri_same_endpoint_reordered: str
) -> None:
    """Same endpoint, different remark + reordered query params -> same
    identity (ARCH §3: identity excludes remark; param order must not
    matter since fields are looked up by name, not position).
    """
    cfg_a = extract_configs(vless_uri)[0]
    cfg_b = extract_configs(vless_uri_same_endpoint_reordered)[0]

    assert cfg_a.remark != cfg_b.remark
    assert cfg_a.identity == cfg_b.identity


def test_identity_same_for_ss_legacy_and_sip002_equivalent_encoding(
    ss_sip002_uri: str, ss_legacy_uri: str
) -> None:
    """Same method/password/host/port, encoded two different ways (SIP002
    vs legacy base64) -> same identity.
    """
    cfg_sip002 = extract_configs(ss_sip002_uri)[0]
    cfg_legacy = extract_configs(ss_legacy_uri)[0]

    assert cfg_sip002.raw_uri != cfg_legacy.raw_uri
    assert cfg_sip002.identity == cfg_legacy.identity


def test_identity_differs_for_different_endpoints(
    ss_sip002_uri: str, ss_different_endpoint_uri: str
) -> None:
    cfg_a = extract_configs(ss_sip002_uri)[0]
    cfg_b = extract_configs(ss_different_endpoint_uri)[0]

    assert cfg_a.identity != cfg_b.identity


def test_identity_differs_across_protocols_for_same_looking_auth() -> None:
    """The protocol itself is part of the identity tuple: a vless and a
    trojan config that happen to share host/port/auth-string must not
    collide.
    """
    same_uuid = "b831381d-6324-4d53-ad4f-8cda48b30811"
    identity_vless = compute_identity("vless", "shared.example.com", 443, same_uuid, "tcp", "tls")
    identity_trojan = compute_identity("trojan", "shared.example.com", 443, same_uuid, "tcp", "tls")
    assert identity_vless != identity_trojan


def test_identity_is_stable_sha256_hex() -> None:
    identity = compute_identity("vless", "Host.Example.com", 443, "abc", "ws", "tls")
    assert len(identity) == 64
    assert all(c in "0123456789abcdef" for c in identity)
    # Case-insensitive host must normalize identically.
    identity_upper_host = compute_identity("vless", "HOST.EXAMPLE.COM", 443, "abc", "ws", "tls")
    assert identity == identity_upper_host


# --- raw_uri verbatim preservation -----------------------------------------


def test_raw_uri_preserved_verbatim_for_every_protocol(
    vmess_uri: str, vless_uri: str, trojan_uri: str, ss_sip002_uri: str, ss_legacy_uri: str
) -> None:
    for original in (vmess_uri, vless_uri, trojan_uri, ss_sip002_uri, ss_legacy_uri):
        configs = extract_configs(original)
        assert len(configs) == 1
        assert configs[0].raw_uri == original


def test_raw_uri_preserved_verbatim_within_mixed_corpus(mixed_corpus_text: str) -> None:
    configs = extract_configs(mixed_corpus_text)
    for cfg in configs:
        assert cfg.raw_uri in mixed_corpus_text
