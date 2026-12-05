"""RFed v3 wire-format constants.

Mirrors the canonical wire format of the RFed standard, version 3
(``RFed/spec/RFed.md`` — the standard of the new-version node) and
``@reticulum/rfed``'s ``src/constants.js``. These values are protocol-invariant:
any change silently breaks interoperability with the Python and JS reference
nodes, so every number here carries its spec section.
"""

from __future__ import annotations

# ── Addresses (§2) ────────────────────────────────────────────────────────

#: rfed app namespace shared by the node, device and bridge destinations.
APP_NAME = "rfed"

#: The node's one RFed address — "heavy link for heavy use" (§2).
NODE_LINK_NAME = "rfed.link"
#: The device's wake address aspect, under the device's alias identity (§6.2).
DEVICE_NOTIFY_NAME = "rfed.notify"
#: The push bridge's one address (§6.4).
PUSH_BRIDGE_NAME = "rfed.push"
#: The device's LXMF delivery address aspect (the Device Address, §1).
LXMF_DELIVERY_NAME = "lxmf.delivery"

#: Protocol version announced by a node of this standard (§2). A device of
#: this standard uses only nodes that announce 3 (§11.1).
PROTOCOL_VERSION = 3

# ── Request paths (§3.3) ──────────────────────────────────────────────────

#: ``/hello`` — the one request that opens a device's session (§3.2).
PATH_HELLO = "/hello"
PATH_CHANNEL_SUBSCRIBE = "/channel/subscribe"
PATH_CHANNEL_UNSUBSCRIBE = "/channel/unsubscribe"
PATH_CHANNEL_PUBLISH = "/channel/publish"
PATH_CHANNEL_PULL = "/channel/pull"
PATH_DISTRO_REGISTER = "/distro/register"
PATH_DISTRO_UNREGISTER = "/distro/unregister"
PATH_DISTRO_ANNOUNCE = "/distro/announce"
PATH_DISTRO_PULL = "/distro/pull"
PATH_DISTRO_SYNC = "/distro/sync"
PATH_NOTIFY_REGISTER = "/notify/register"
PATH_NOTIFY_UNREGISTER = "/notify/unregister"
PATH_PROPAGATION_UPLOAD = "/propagation/upload"
PATH_PROPAGATION_GET = "/propagation/get"
PATH_BACKUP = "/backup"
#: Forget me — ends every registration at the node (§3.6).
PATH_FORGET = "/forget"

#: Node → device pushes on the device's link (§3.3, §3.4).
PATH_CHANNEL_DELIVERY = "/channel/delivery"
PATH_LXMF_DELIVERY = "/lxmf/delivery"

#: Node → node sync (§9) and the bridge's two requests (§6.4), named for
#: completeness; the device client speaks none of them yet.
PATH_NODE_OFFER = "/node/offer"
PATH_BRIDGE_REGISTER = "/register"
PATH_BRIDGE_UNREGISTER = "/unregister"

# ── Refusal reasons (§3.3) ────────────────────────────────────────────────

REFUSAL_NO_IDENTITY = "no_identity"
REFUSAL_NO_HELLO = "no_hello"
REFUSAL_INVALID = "invalid"
REFUSAL_FAILED = "failed"
REFUSAL_STAMP_INVALID = "stamp_invalid"
REFUSAL_TOO_LARGE = "too_large"
REFUSAL_IS_DISTRO = "is_distro"
REFUSAL_NOT_REGISTERED = "not_registered"
REFUSAL_BAD_SIGNATURE = "bad_signature"
REFUSAL_NOT_ALLOWED = "not_allowed"
REFUSAL_TOO_MANY = "too_many"
REFUSAL_NO_BACKUP = "no_backup"

# ── Sizes ─────────────────────────────────────────────────────────────────

#: Length of an Identity public-key bundle (X25519 ‖ Ed25519) (§1).
PUBLIC_KEY_LENGTH = 64
#: Length of a 16-byte channel/destination hash (§1 conventions).
HASH_LENGTH = 16
#: Size in bytes of an LXMF proof-of-work stamp (§4.2).
STAMP_SIZE = 32

# ── Channel codec (between clients; posts are opaque ``bin`` to the node) ─

#: The 4-byte ASCII magic prefixing the RTID source-identity prelude inside
#: the channel EC envelope. Between-clients framing (§4.2).
MAGIC_RTID = b"RTID"
#: Length of the RTID magic prelude.
MAGIC_LENGTH = 4
#: Length of the full RTID prelude: magic(4) ‖ sender_pub(64).
PRELUDE_LENGTH = MAGIC_LENGTH + PUBLIC_KEY_LENGTH  # 68
#: Stamp expansion rounds for a channel post (§4.2).
STAMP_EXPAND_ROUNDS = 16

# ── Distro Sync mark (§5.5) ───────────────────────────────────────────────

#: The 16 ASCII bytes marking a Distro Sync message (§5.5).
DISTRO_SYNC_MARK = b"rfed.distro.sync"

# ── Limits (§10) ──────────────────────────────────────────────────────────

#: Largest post a node accepts (§4.2, §10).
POST_MAX_BYTES = 1_000_000
#: The most bytes one pull page carries, counted as msgpack packs them (§3.5).
PULL_PAGE_BYTES = 1_048_511
#: Most relays one device may register (§10).
RELAY_LIMIT = 4
#: Most wakes a node has on their way to one device (§6.1).
WAKES_IN_FLIGHT = 2
#: Distro Sync wakes at 64 waiting messages of the Distro (§5.5).
DISTRO_SYNC_WAKE_COUNT = 64
#: …or with the whole queue three-quarters full (§5.5).
QUEUE_FULL_FRACTION = 0.75
#: Node peer sync: the most one hand-over carries (§9.2; megabyte = 1e6 bytes).
HANDOVER_MAX_BYTES = 100_000_000
#: Node peer sync: the hour's budget for all peers together (§9.2).
HANDOVER_HOURLY_BYTES = 1_000_000_000
#: How long a node remembers every stored item's id (§10).
ID_MEMORY_SECS = 180 * 24 * 3600

# ── Expiry (§10) ──────────────────────────────────────────────────────────

#: A channel subscription lives 30 days after the device's last hello (§10).
SUBSCRIPTION_EXPIRY_SECS = 30 * 24 * 3600
#: A Distro registration and a relay live one year (365 days) after it (§10).
YEAR_EXPIRY_SECS = 365 * 24 * 3600
#: A queue entry lives 7 days (§10).
QUEUE_ENTRY_EXPIRY_SECS = 7 * 24 * 3600
#: A stored post or Distro message lives 30 days (§10).
ITEM_TTL_SECS = 30 * 24 * 3600
#: A push token at a bridge lives one year after its last ``/register`` (§6.4).
PUSH_TOKEN_TTL_SECS = 365 * 24 * 3600
#: Seconds between a node's announces of its link address (§2).
ANNOUNCE_INTERVAL_SECS = 6 * 3600

# ── Default tier policy (§10) ─────────────────────────────────────────────

#: Default-tier stamp cost: 0 asks no stamp until the operator sets one (§10).
DEFAULT_STAMP_COST = 0
#: Default-tier downward cost tolerance (§10).
DEFAULT_STAMP_FLEXIBILITY = 3
#: VIP-tier downward cost tolerance (§10).
VIP_STAMP_FLEXIBILITY = 2
#: Default-tier deferred queue entries (§10).
DEFAULT_QUEUE_LIMIT = 256
#: VIP-tier deferred queue entries (§10).
VIP_QUEUE_LIMIT = 1024
#: Pull-page item cap (both tiers, §10).
DEFAULT_PULL_BATCH_LIMIT = 25
#: Whole-queue cap across all devices (§10).
GLOBAL_QUEUE_LIMIT = 4096
#: Default storage for posts and Distro messages (§10; megabyte = 1e6).
DEFAULT_STORAGE_LIMIT_BYTES = 2_000_000_000

__all__ = [
    "APP_NAME",
    "NODE_LINK_NAME",
    "DEVICE_NOTIFY_NAME",
    "PUSH_BRIDGE_NAME",
    "LXMF_DELIVERY_NAME",
    "PROTOCOL_VERSION",
    "PATH_HELLO",
    "PATH_CHANNEL_SUBSCRIBE",
    "PATH_CHANNEL_UNSUBSCRIBE",
    "PATH_CHANNEL_PUBLISH",
    "PATH_CHANNEL_PULL",
    "PATH_DISTRO_REGISTER",
    "PATH_DISTRO_UNREGISTER",
    "PATH_DISTRO_ANNOUNCE",
    "PATH_DISTRO_PULL",
    "PATH_DISTRO_SYNC",
    "PATH_NOTIFY_REGISTER",
    "PATH_NOTIFY_UNREGISTER",
    "PATH_PROPAGATION_UPLOAD",
    "PATH_PROPAGATION_GET",
    "PATH_BACKUP",
    "PATH_FORGET",
    "PATH_CHANNEL_DELIVERY",
    "PATH_LXMF_DELIVERY",
    "PATH_NODE_OFFER",
    "PATH_BRIDGE_REGISTER",
    "PATH_BRIDGE_UNREGISTER",
    "REFUSAL_NO_IDENTITY",
    "REFUSAL_NO_HELLO",
    "REFUSAL_INVALID",
    "REFUSAL_FAILED",
    "REFUSAL_STAMP_INVALID",
    "REFUSAL_TOO_LARGE",
    "REFUSAL_IS_DISTRO",
    "REFUSAL_NOT_REGISTERED",
    "REFUSAL_BAD_SIGNATURE",
    "REFUSAL_NOT_ALLOWED",
    "REFUSAL_TOO_MANY",
    "REFUSAL_NO_BACKUP",
    "MAGIC_RTID",
    "MAGIC_LENGTH",
    "PRELUDE_LENGTH",
    "PUBLIC_KEY_LENGTH",
    "HASH_LENGTH",
    "STAMP_SIZE",
    "STAMP_EXPAND_ROUNDS",
    "DISTRO_SYNC_MARK",
    "POST_MAX_BYTES",
    "PULL_PAGE_BYTES",
    "RELAY_LIMIT",
    "WAKES_IN_FLIGHT",
    "DISTRO_SYNC_WAKE_COUNT",
    "QUEUE_FULL_FRACTION",
    "HANDOVER_MAX_BYTES",
    "HANDOVER_HOURLY_BYTES",
    "ID_MEMORY_SECS",
    "SUBSCRIPTION_EXPIRY_SECS",
    "YEAR_EXPIRY_SECS",
    "QUEUE_ENTRY_EXPIRY_SECS",
    "ITEM_TTL_SECS",
    "PUSH_TOKEN_TTL_SECS",
    "ANNOUNCE_INTERVAL_SECS",
    "DEFAULT_STAMP_COST",
    "DEFAULT_STAMP_FLEXIBILITY",
    "VIP_STAMP_FLEXIBILITY",
    "DEFAULT_QUEUE_LIMIT",
    "VIP_QUEUE_LIMIT",
    "DEFAULT_PULL_BATCH_LIMIT",
    "GLOBAL_QUEUE_LIMIT",
    "DEFAULT_STORAGE_LIMIT_BYTES",
]
