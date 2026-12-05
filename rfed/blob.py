"""rfed channel message envelope codec (the "RTID" prelude).

A channel post is an application payload wrapped in the RTID source-identity
prelude, then EC-encrypted to the channel identity. The resulting
``inner_blob`` is the **post** (§4.2): the opaque ``bin`` the node stores,
syncs and fans out verbatim — the node never decrypts or inspects it. The
proof-of-work stamp is a separate ``/channel/publish`` field the device makes
over ``channel(16) ‖ post`` (§4.2), so the wrapper carries no stamp.

Layered wire format (``RFed/spec/RFed.md``, the RTID framing between clients)::

    plaintext  = "RTID"(4) ‖ sender_identity_pub(64) ‖ payload
    inner_blob = EC_encrypt(channel_identity.X25519_pub, plaintext)
    post       = inner_blob

For the LXMF variant the ``payload`` is the LXMF tail (``source_hash(16) ‖
signature(64) ‖ msgpack_payload``), reconstructed by
:func:`unwrap_channel_message` into a full LXMF message.

``source_hash`` is the sender's ``lxmf.delivery`` *destination* hash —
``truncated_hash(name_hash("lxmf.delivery") ‖ identity_hash)`` — NOT the bare
identity hash. Integrity is the LXMF Ed25519 signature. The channel private
key alone does **not** protect Reticulum's known-destinations cache — it is
derived from the channel name, so anyone who knows the name holds it — so
receivers MUST verify the prelude key binds to ``source_hash`` (its
``lxmf.delivery`` destination hash equals ``source_hash``) before remembering
it ("Key binding").

Applications may carry other inner formats instead of the LXMF tail: the node
treats ``inner_blob`` opaquely, so the plaintext after the RTID prelude is a
private agreement between publishers and subscribers of a channel (keyed by
``channel_hash``); use :meth:`rfed.client.RFedClient.publish_raw` /
:meth:`rfed.client.RFedClient.subscribe_raw` for those.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import RNS

from rfed._lxmf import DESTINATION_LENGTH, LxmfMessage
from rfed.channel import delivery_hash_for
from rfed.constants import (
    HASH_LENGTH,
    MAGIC_LENGTH,
    MAGIC_RTID,
    PRELUDE_LENGTH,
    PUBLIC_KEY_LENGTH,
)

__all__ = [
    "ChannelPost",
    "DecodedChannelMessage",
    "DecodedRawMessage",
    "wrap_channel_message",
    "wrap_raw_channel_message",
    "unwrap_channel_message",
    "unwrap_raw_channel_message",
    "post_id",
]


@dataclass(frozen=True)
class ChannelPost:
    """One wrapped channel post: the v3 ``/channel/publish`` payload parts.

    The post itself is ``inner_blob`` — the EC-encrypted RTID envelope, opaque
    to the node (§4.2). The stamp is not part of it: the device makes it over
    ``channel_hash ‖ inner_blob`` and hands it in beside the post.
    """

    channel_hash: bytes
    channel_delivery_hash: bytes
    inner_blob: bytes


@dataclass
class DecodedChannelMessage:
    """A decoded LXMF-framed channel post."""

    message: LxmfMessage
    sender_pub: bytes
    sender_identity: RNS.Identity
    source_hash: bytes
    signature_valid: bool


@dataclass
class DecodedRawMessage:
    """A decoded raw (non-LXMF) channel post.

    The ``payload`` is the application's own bytes, carried after the RTID
    prelude; the application authenticates it by its own means (§4.2 — the
    post is opaque to the node).
    """

    payload: bytes
    sender_pub: bytes
    sender_identity: RNS.Identity


def post_id(channel_hash: bytes, post: bytes) -> bytes:
    """A post's id: the first 16 bytes of SHA-256(channel ‖ post) (§4.2).

    The node makes the id this way, so it is the same at every node; a device
    needs it only to recognise its own posts (e.g. against a wake or a
    delivered copy of one it made itself).
    """
    return RNS.Identity.full_hash(bytes(channel_hash) + bytes(post))[:HASH_LENGTH]


def _rtid_envelope(channel_identity: RNS.Identity, sender_pub: bytes, payload: bytes) -> bytes:
    """EC-encrypt ``RTID ‖ sender_pub ‖ payload`` to the channel identity."""
    if len(sender_pub) != PUBLIC_KEY_LENGTH:
        raise ValueError(
            f"rfed sender public key must be {PUBLIC_KEY_LENGTH} bytes, got {len(sender_pub)}"
        )
    return channel_identity.encrypt(MAGIC_RTID + bytes(sender_pub) + bytes(payload))


def _rtid_open(inner_blob: bytes, channel_identity: RNS.Identity) -> tuple:
    """Decrypt an inner blob and split off the RTID prelude.

    Returns ``(sender_pub, payload)``; raises ``ValueError`` on decryption
    failure, a short plaintext or a missing ``RTID`` magic.
    """
    plaintext = channel_identity.decrypt(bytes(inner_blob))
    if plaintext is None:
        raise ValueError("rfed inner_blob EC-decryption failed (wrong channel?)")
    plaintext = bytes(plaintext)
    if len(plaintext) < PRELUDE_LENGTH:
        raise ValueError(f"rfed prelude plaintext too short: {len(plaintext)} bytes")

    magic = plaintext[:MAGIC_LENGTH]
    if magic != MAGIC_RTID:
        raise ValueError(f'rfed prelude magic mismatch: expected "RTID", got {magic!r}')

    sender_pub = plaintext[MAGIC_LENGTH:PRELUDE_LENGTH]
    return sender_pub, plaintext[PRELUDE_LENGTH:]


def _identity_from_pub(sender_pub: bytes) -> RNS.Identity:
    sender_identity = RNS.Identity(create_keys=False)
    sender_identity.load_public_key(sender_pub)
    return sender_identity


def wrap_channel_message(
    *,
    channel_identity: RNS.Identity,
    sender_identity: RNS.Identity,
    sender_lxm_delivery_hash: bytes,
    lxm_message: LxmfMessage,
) -> ChannelPost:
    """Wrap an LXMF message into a channel post (the v3 ``/channel/publish`` post).

    The LXMF message is serialised (signed by ``sender_identity``), the RTID
    prelude + sender public key are prepended to the LXMF tail, and the whole
    thing is EC-encrypted to the channel identity. The stamp is **not** part
    of the post: the caller makes it over ``channel_hash ‖ inner_blob`` (§4.2)
    — see :meth:`rfed.client.RFedClient.publish`.

    ``lxm_message.destination_hash`` / ``source_hash`` are forced to the correct
    ``lxmf.delivery`` hashes (channel and sender respectively) so the classic
    "source_hash is the identity hash" bug cannot occur.
    """
    channel_hash = channel_identity.hash
    channel_delivery_hash = delivery_hash_for(channel_identity)

    # Force correct LXMF addressing: source_hash MUST be the sender's
    # lxmf.delivery destination hash, never the bare identity hash.
    lxm_message.destination_hash = bytes(channel_delivery_hash)
    lxm_message.source_hash = bytes(sender_lxm_delivery_hash)

    wire = lxm_message.serialize(sender_identity)
    sender_pub = sender_identity.get_public_key()
    # LXMF tail = wire after the destination hash: source ‖ signature ‖ payload.
    lxmf_tail = wire[DESTINATION_LENGTH:]

    inner_blob = _rtid_envelope(channel_identity, sender_pub, lxmf_tail)
    return ChannelPost(
        channel_hash=bytes(channel_hash),
        channel_delivery_hash=bytes(channel_delivery_hash),
        inner_blob=bytes(inner_blob),
    )


def wrap_raw_channel_message(
    *,
    channel_identity: RNS.Identity,
    sender_identity: RNS.Identity,
    payload: bytes,
) -> ChannelPost:
    """Wrap arbitrary (non-LXMF) bytes into a channel post.

    Like :func:`wrap_channel_message` but skips LXMF serialisation entirely.
    The plaintext is just the RTID prelude (magic + sender public key) followed
    by the raw payload bytes — the application payload is self-describing and
    self-authenticating (e.g. a Dacar delta carries its own issuer hash,
    Ed25519 signature and timestamp), so the LXMF destination/source/signature
    framing is redundant and only wastes MTU.

    The RTID prelude is retained so the post is identifiable as a rfed channel
    message and the sender identity is recoverable by subscribers. The node
    treats ``inner_blob`` opaquely — it never decrypts or inspects it — so
    this is compatible with every node of the standard. Only subscribers
    holding the channel private key can recover the payload.
    """
    channel_hash = channel_identity.hash
    channel_delivery_hash = delivery_hash_for(channel_identity)
    inner_blob = _rtid_envelope(
        channel_identity, sender_identity.get_public_key(), payload
    )
    return ChannelPost(
        channel_hash=bytes(channel_hash),
        channel_delivery_hash=bytes(channel_delivery_hash),
        inner_blob=bytes(inner_blob),
    )


def unwrap_channel_message(
    *, inner_blob: bytes, channel_identity: RNS.Identity, channel_delivery_hash: bytes
) -> DecodedChannelMessage:
    """Decrypt and reconstruct an LXMF message from a channel ``inner_blob``.

    Inverse of :func:`wrap_channel_message`: EC-decrypts with the channel
    identity, verifies the RTID magic, extracts the embedded sender public key,
    and feeds the reconstructed LXMF wire block to
    :meth:`LxmfMessage.deserialize`. The prelude key is **bound** to the
    message before anything is remembered: the key's own ``lxmf.delivery``
    destination hash must equal the ``source_hash`` taken verbatim from the
    LXMF tail, or the post is rejected and nothing is cached ("Key binding" —
    without it, anyone who knows the channel name could overwrite a contact's
    cached key). The sender identity is then cached via
    :func:`RNS.Identity.remember` so subsequent messages from the same sender
    validate without the prelude (best-effort).

    The returned ``signature_valid`` is then the integrity check of the
    accepted post: a forged ``sender_identity_pub`` produces a signature
    mismatch.
    """
    sender_pub, lxmf_tail = _rtid_open(inner_blob, channel_identity)
    if len(lxmf_tail) < DESTINATION_LENGTH:
        raise ValueError(
            f"rfed LXMF tail too short: {len(lxmf_tail)} bytes"
        )

    # Reconstruct the canonical LXMF block: dest_hash(16) ‖ source ‖ sig ‖ payload.
    full_wire = bytes(channel_delivery_hash) + lxmf_tail
    message = LxmfMessage.deserialize(full_wire, sender_pub)

    sender_identity = _identity_from_pub(sender_pub)

    # Key binding (MUST, before remembering): the prelude key's own
    # lxmf.delivery destination hash must equal the source_hash claimed in
    # the LXMF tail. On mismatch reject the post and remember nothing.
    sender_delivery_hash = delivery_hash_for(sender_identity)
    if sender_delivery_hash != message.source_hash:
        raise ValueError(
            "rfed prelude key binding failed: sender's lxmf.delivery hash "
            "does not match the LXMF source_hash"
        )

    # Cache the sender identity so future messages validate without the prelude.
    # Best-effort: decode must still succeed without it.
    try:
        RNS.Identity.remember(
            message.hash or message.source_hash,
            message.source_hash,
            sender_pub,
            None,
        )
    except Exception:
        pass

    return DecodedChannelMessage(
        message=message,
        sender_pub=bytes(sender_pub),
        sender_identity=sender_identity,
        source_hash=message.source_hash,
        signature_valid=message.signature_validated,
    )


def unwrap_raw_channel_message(
    *, inner_blob: bytes, channel_identity: RNS.Identity
) -> DecodedRawMessage:
    """Decrypt a raw (non-LXMF) channel post.

    Inverse of :func:`wrap_raw_channel_message`: EC-decrypts with the channel
    identity, verifies the RTID magic, and returns the application payload with
    the prelude's sender public key. No envelope signature exists here — the
    application authenticates the payload by its own means.
    """
    sender_pub, payload = _rtid_open(inner_blob, channel_identity)
    return DecodedRawMessage(
        payload=bytes(payload),
        sender_pub=bytes(sender_pub),
        sender_identity=_identity_from_pub(sender_pub),
    )
