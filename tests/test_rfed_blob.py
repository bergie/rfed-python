"""Tests for the rfed RTID channel envelope (:mod:`rfed.blob`).

Covers the wrap/unwrap round-trip, the integrity invariants from
``RFed/SPEC.md`` ("CANONICAL WIRE FORMAT"), and the prelude **key binding**
(SPEC, introduced upstream 2026-09-27): the prelude sender key's own
``lxmf.delivery`` destination hash must equal the ``source_hash`` taken from
the LXMF tail, checked *before* the key is remembered in Reticulum's
known-destinations cache; a mismatching post is rejected and nothing is
cached.

Runs entirely offline — only RNS cryptography primitives are used, no live
Reticulum transport.
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

import RNS

from rfed._lxmf import LxmfMessage
from rfed.blob import (
    unwrap_channel_message,
    unwrap_raw_channel_message,
    wrap_channel_message,
    wrap_raw_channel_message,
)
from rfed.channel import delivery_hash_for, derive_channel
from rfed.constants import MAGIC_LENGTH, PUBLIC_KEY_LENGTH, PRELUDE_LENGTH

CHANNEL_NAME = "public.test"


def _fixture():
    channel_identity, channel_hash = derive_channel(CHANNEL_NAME)
    sender_identity = RNS.Identity()
    return {
        "channel_identity": channel_identity,
        "channel_hash": channel_hash,
        "channel_delivery_hash": delivery_hash_for(channel_identity),
        "sender_identity": sender_identity,
        "sender_delivery_hash": delivery_hash_for(sender_identity),
    }


def _wrap(f, content=b"round-trip body", title=b"t"):
    return wrap_channel_message(
        channel_identity=f["channel_identity"],
        sender_identity=f["sender_identity"],
        sender_lxm_delivery_hash=f["sender_delivery_hash"],
        lxm_message=LxmfMessage(content=content, title=title),
    )


class TestRoundTrip(unittest.TestCase):
    def test_decodes_content_sender_and_signature(self):
        f = _fixture()
        wrapped = _wrap(f)
        decoded = unwrap_channel_message(
            inner_blob=wrapped.inner_blob,
            channel_identity=f["channel_identity"],
            channel_delivery_hash=f["channel_delivery_hash"],
        )
        self.assertEqual(decoded.message.content, b"round-trip body")
        self.assertEqual(decoded.message.title, b"t")
        self.assertTrue(decoded.signature_valid)
        self.assertEqual(decoded.sender_pub, f["sender_identity"].get_public_key())
        self.assertEqual(decoded.source_hash, f["sender_delivery_hash"])


class TestKeyBinding(unittest.TestCase):
    """The prelude key must bind to the LXMF source_hash before remembering."""

    def test_mismatching_source_hash_is_rejected_and_remembered_nowhere(self):
        f = _fixture()
        wrapped = _wrap(f, content=b"binding test")

        # Rewrite the LXMF tail's source_hash to an impostor's lxmf.delivery
        # hash while keeping the genuine prelude key: the claimed source no
        # longer matches the key that signed, so the binding MUST fail.
        plaintext = bytearray(f["channel_identity"].decrypt(bytes(wrapped.inner_blob)))
        impostor = RNS.Identity()
        plaintext[PRELUDE_LENGTH : PRELUDE_LENGTH + 16] = delivery_hash_for(impostor)
        forged_blob = f["channel_identity"].encrypt(bytes(plaintext))

        with patch(
            "RNS.Identity.Identity.remember", wraps=RNS.Identity.remember
        ) as remember:
            with self.assertRaisesRegex(ValueError, "binding"):
                unwrap_channel_message(
                    inner_blob=forged_blob,
                    channel_identity=f["channel_identity"],
                    channel_delivery_hash=f["channel_delivery_hash"],
                )
        self.assertEqual(remember.call_count, 0, "nothing may be cached for a rejected post")

    def test_self_consistent_forgery_passes_binding_but_fails_signature(self):
        """A tampered prelude key with a matching source_hash passes the
        binding (both refer to the fake identity) and must then be caught by
        the LXMF signature check."""
        f = _fixture()
        wrapped = _wrap(f, content=b"forge me")

        plaintext = bytearray(f["channel_identity"].decrypt(bytes(wrapped.inner_blob)))
        plaintext[MAGIC_LENGTH] ^= 0x01  # flip a bit inside sender_identity_pub
        tampered_pub = bytes(plaintext[MAGIC_LENGTH:PRELUDE_LENGTH])
        tampered_identity = RNS.Identity(create_keys=False)
        tampered_identity.load_public_key(tampered_pub)
        plaintext[PRELUDE_LENGTH : PRELUDE_LENGTH + 16] = delivery_hash_for(
            tampered_identity
        )
        tampered_blob = f["channel_identity"].encrypt(bytes(plaintext))

        decoded = unwrap_channel_message(
            inner_blob=tampered_blob,
            channel_identity=f["channel_identity"],
            channel_delivery_hash=f["channel_delivery_hash"],
        )
        self.assertFalse(decoded.signature_valid)


class TestRejections(unittest.TestCase):
    def test_wrong_channel_identity_fails_decryption(self):
        f = _fixture()
        wrapped = _wrap(f)
        wrong_channel_identity, _ = derive_channel("public.wrong")
        with self.assertRaisesRegex(ValueError, "decryption"):
            unwrap_channel_message(
                inner_blob=wrapped.inner_blob,
                channel_identity=wrong_channel_identity,
                channel_delivery_hash=delivery_hash_for(wrong_channel_identity),
            )

    def test_missing_rtid_magic_is_rejected(self):
        f = _fixture()
        bad = bytearray(b"RTID")
        bad[0] = 0x00  # corrupt the magic
        rest = bytes(PUBLIC_KEY_LENGTH + 16 + 64 + 8)
        inner_blob = f["channel_identity"].encrypt(bytes(bad) + rest)
        with self.assertRaisesRegex(ValueError, "magic"):
            unwrap_channel_message(
                inner_blob=inner_blob,
                channel_identity=f["channel_identity"],
                channel_delivery_hash=f["channel_delivery_hash"],
            )


class TestRawCodec(unittest.TestCase):
    """The raw (non-LXMF) inner format: RTID prelude + application payload."""

    def test_raw_round_trip(self):
        f = _fixture()
        wrapped = wrap_raw_channel_message(
            channel_identity=f["channel_identity"],
            sender_identity=f["sender_identity"],
            payload=b"application bytes",
        )
        decoded = unwrap_raw_channel_message(
            inner_blob=wrapped.inner_blob,
            channel_identity=f["channel_identity"],
        )
        self.assertEqual(decoded.payload, b"application bytes")
        self.assertEqual(decoded.sender_pub, f["sender_identity"].get_public_key())

    def test_raw_post_is_opaque_to_the_node(self):
        """The v3 post is the inner blob alone — the wrapper carries no stamp,
        and nothing but the encryption frames the plaintext."""
        f = _fixture()
        wrapped = wrap_raw_channel_message(
            channel_identity=f["channel_identity"],
            sender_identity=f["sender_identity"],
            payload=b"x",
        )
        self.assertEqual(wrapped.channel_hash, f["channel_hash"])
        # The ChannelPost carries no stamp field at all: the stamp is a
        # separate /channel/publish field the device makes over channel ‖ post.
        self.assertEqual(frozenset(wrapped.__dataclass_fields__), {"channel_hash", "channel_delivery_hash", "inner_blob"})
        # Decrypting the post reveals the RTID plaintext, no stamp frame.
        plaintext = f["channel_identity"].decrypt(bytes(wrapped.inner_blob))
        self.assertEqual(bytes(plaintext)[:MAGIC_LENGTH], b"RTID")

    def test_wrong_sender_key_length_is_rejected(self):
        from rfed.blob import _rtid_envelope

        f = _fixture()
        with self.assertRaisesRegex(ValueError, "64 bytes"):
            _rtid_envelope(f["channel_identity"], b"\x01" * 32, b"x")


class TestPostId(unittest.TestCase):
    def test_post_id_is_first_16_bytes_of_sha256_channel_post(self):
        import hashlib

        from rfed.blob import post_id

        channel_hash = b"\x01" * 16
        post = b"post bytes"
        expected = hashlib.sha256(channel_hash + post).digest()[:16]
        self.assertEqual(post_id(channel_hash, post), expected)


if __name__ == "__main__":
    unittest.main()
