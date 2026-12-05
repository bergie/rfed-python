# Changelog

All notable changes to rfed will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.2.0] - 2026-12-05

### Changed
- **Port to the RFed standard, version 3** (`RFed/spec/RFed.md` in the
  reference repository — the standard of the new-version node), mirroring
  `@reticulum/rfed` 0.11 Phase 1: one link per node instead of the split
  destinations. `RFedClient` now speaks §2, §3 and §4: `connect(node_hash)`
  opens the link to the node's `rfed.link` and identifies with Reticulum's
  link identify; `hello(active, since)` opens the session and decodes the
  six-list answer (channels, Distros, relays, waiting, LXMF held, VIP cost);
  `subscribe`/`unsubscribe`/`subscribe_raw` carry the wake flag (`[channel,
  wake]`, §4.1); `publish`/`publish_raw`/`publish_post` send `/channel/publish`
  `[channel, post, stamp]` (§4.2) and answer `[true]` — no more fire-and-forget
  DATA packets, so an under-stamped post is refused with a reason instead of
  dropped; `pull`/`pull_all` read `[true, [post, …], more]` pages (§3.5, §4.4);
  `forget()` ends every registration (§3.6). The node's pushes
  (`/channel/delivery`, §3.4) arrive on the held link and dispatch to the
  `on_message` callback as `DecodedPost` records; the client's `[true]` is the
  proof of delivery, refusals use the node's own reasons (`failed`,
  `invalid`).
- **The stamp cost now comes from the node's announce** (§2, §4.2):
  app_data `[name, cost | nil, version 3, backup]`, captured via the announce
  handler and RNS 1.6's `Identity.recall_app_data` when available. The v1
  per-channel `/rfed/subscribe` cost cache is gone. `stamp_cost()` reads the
  announced cost, `node_backup()` the backup flag. A publish refused with
  `stamp_invalid` asks the network for the node's announce before raising
  (§4.2). A missing stamp is worth 0, so no stamp is made where the announced
  cost is 0 or absent (§4.2).
- **Removed the v1 wire surface** (breaking): the split destinations
  (`rfed.channel.*`, `rfed.delivery`), the signed-subscribe payload, the
  fanout payload framing (`channel_hash ‖ inner_blob ‖ stamp`), the pull
  error codes `0xF0`/`0xF4` (`RFedPullError`, `SubscribeResult`,
  `PullItem.channel_hash`, `PUBLISH_DATA_MAX`) and the `listen()`/`listen_raw()`
  inbound `rfed.delivery` destination — live delivery now rides the held
  link (§3.4). `rfed.blob` wraps the post as the `inner_blob` alone (`ChannelPost`,
  no stamp framing) and adds `wrap_raw_channel_message`/`unwrap_raw_channel_message`;
  `rfed.stamp`'s material is unchanged (`channel ‖ post`) and the id is now
  exposed as `post_id` (§4.2: first 16 bytes of SHA-256(channel ‖ post), the
  same at every node).
- **RNS floor raised to 1.6** (tested with 1.6.2): the v3 client pairs with
  the reference node's stack — the 1.6.x stamp defaults (stamped announces,
  path requests and link requests, enforced) and
  `RNS.Identity.recall_app_data` (the documented path for the node's announce
  app_data, §2), which the client now calls unconditionally.
- **Breaking for Dacar**: the `dacar.transport.rfed_sync`/`rfed_compact`
  adapters still speak v1 and need a port to this API (compact Deltas ride
  `publish_raw`; the §11.1 fanout callback becomes `on_message`).

## [0.1.2] - 2026-09-28

### Fixed
- `PUBLISH_DATA_MAX` reduced 431 → 384: the historical value was derived
  from the *link* MDU, but the DATA publish path sends a **plain** packet to
  the destination, whose Token envelope (ephemeral pubkey 32 ‖ iv 16 ‖
  hmac 32) plus header and destination hash add 99 bytes over the
  PKCS7-padded payload — a 431-byte publish packed to 531 bytes and raised
  "Packet size of 531 exceeds MTU of 500 bytes" at pack time. The exact
  ceiling is 399 bytes; 384 keeps a block-aligned margin. Publishes of
  385–431 bytes now correctly take the Resource path.

## [0.1.1] - 2026-09-22

### Changed
- README improvements: corrected the license note (EUPL-1.2, same as Dacar
  and reticulum-js) and added an LLM-assistance note.

## [0.1.0] - 2026-09-22

### Added
- Initial release, extracted from the Dacar Python implementation
  (https://github.com/bergie/dacar, `dacar.rfed` subpackage → standalone
  `rfed` package). No API changes — imports move from `dacar.rfed.*` to
  `rfed.*`. Contents:
  - `rfed.constants` — protocol-invariant wire-format constants.
  - `rfed.channel` — deterministic channel derivation (`derive_channel`,
    `delivery_hash_for`, `channel_path`).
  - `rfed._lxmf` — minimal canonical LXMF message wire codec,
    byte-for-byte compatible with Python LXMF `pack()`/`unpack_from_bytes()`.
  - `rfed.blob` — Phase-0 RTID envelope (`wrap_channel_message` /
    `unwrap_channel_message`, fanout/send payload parsing).
  - `rfed.stamp` — standard-LXMF PoW stamp contract at rfed's 16 expansion
    rounds (`generate_channel_stamp` / `validate_channel_stamp` /
    `stamp_workblock` / `stamp_value` / `stamp_valid`).
  - `rfed.client` — `RFedClient`: `subscribe` / `unsubscribe` / `publish` /
    `pull` / `listen` (LXMF envelope), plus the raw `send_publish` /
    `listen_raw` / `channel` / `stamp_cost` primitives for
    application-specific inner formats.
  - `RFedClient.send_publish()` supports oversized channel publishes over
    links, mirroring the reference rfed node and `@reticulum/rfed` 0.8.2.
    Payloads up to the link MDU (`rfed.constants.PUBLISH_DATA_MAX`, 431 B at
    the default 500 B MTU) go out as a single fire-and-forget DATA packet;
    anything larger is sent as an `RNS.Resource` over a link to the
    `rfed.channel.publish` destination (which accepts both paths) and
    awaited to `COMPLETE`.
  - `RFedClient.pull()` raises the new `rfed.client.RFedPullError` when the
    node answers with a numeric error code (`0xF0` ERROR_NO_IDENTITY /
    `0xF4` ERROR_INVALID_DATA) instead of silently returning an empty page,
    so callers can re-identify on a fresh link.

### Changed
- RNS requirement is `>=1.5.4`, pairing with the `@reticulum/*` 0.8.2 wire
  protocol (rfed link publishes, pull error codes).
