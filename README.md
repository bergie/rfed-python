# rfed-python

**Note:** [RFEd upstream](https://github.com/jrl290/RFed) now includes Python support, and so this repository is archived

Python client for **[RFed (Reticulum Federation)](https://github.com/jrl290/RFed)**
— publish/subscribe channels over [Reticulum](https://github.com/markqvist/Reticulum),
speaking the RFed standard, **version 3** (`RFed/spec/RFed.md`, the standard of
the new-version node).

A port of the device side of ``@reticulum/rfed`` 0.11 (JavaScript), byte-
compatible with the reference RFed node in the same repository and with any
node of the standard: channel hashes, EC envelopes, LXMF tails and PoW stamps
cross-validate across implementations. Extracted from the
[Dacar](https://github.com/bergie/dacar) Python implementation, where it was
originally developed.

## Install

```sh
pip install rfed
```

Dependencies: [`rns`](https://pypi.org/project/rns/) (>= 1.6, tested with
1.6.2) and
`msgpack` — the same stack the rest of the Reticulum ecosystem uses.

## Usage

Everything a device asks of a node, and everything the node sends it while
connected, travels on **one link** to the node's `rfed.link` (RFed §3). The
device identifies with Reticulum's link identify, says `/hello`, and is then
served. The stamp cost of a post comes from the node's announce (§2) —
app_data `[name, cost | nil, version 3, backup]`.

```python
import RNS
from rfed._lxmf import LxmfMessage
from rfed.client import RFedClient

reticulum = RNS.Reticulum()  # boots a transport (e.g. AutoInterface)
identity = RNS.Identity()    # your device identity; its lxmf.delivery hash is the Device Address
client = RFedClient(identity, reticulum)

NODE = bytes.fromhex("…")            # the node's rfed.link destination hash
CHANNEL = "my.channel.v1"

# Connect: link + identify. Watches the node's announce for the stamp cost.
client.connect(NODE)

# Hello: opens the session. Nothing else is served before it (§3.1–3.2).
answer = client.hello()
print(answer.channels, answer.waiting, answer.lxmf_held)

# Subscribe, with the wake flag (§4.1).
client.subscribe(CHANNEL, wake=True)

# Publish — the client stamps at the node's announced cost (§4.2).
message = LxmfMessage(content=b"hello over rfed")
client.publish(CHANNEL, message)

# Live deliveries the node pushes on the held link (§3.4); the client's
# [true] answer is the proof of delivery.
def on_message(decoded):
    print(decoded.message.content, decoded.signature_valid)

client.on_message = on_message

# Or catch up: pull the node's queued posts, paging until drained (§3.5).
while True:
    page = client.pull(CHANNEL)
    for post in page.posts:
        ...
    if not page.more:
        break
```

RFed treats the encrypted post (`inner_blob`) **opaquely**, so applications
may carry their own inner format instead of the LXMF envelope (Dacar, for
example, ships a compact Delta format that fits more payload under the RNS
MTU). For that, use the raw path:

- `client.subscribe_raw(CHANNEL)` / `client.publish_raw(CHANNEL, payload)` —
  same wire protocol; the payload rides the RTID prelude without the LXMF
  envelope,
- `client.on_message` then delivers `DecodedPost(kind="raw")` records whose
  `payload` holds the application's own bytes, with the sender's public key
  in `sender_pub`.

The client holds the link from `connect()` to `close()`. `/forget` (§3.6)
ends every registration at the node; nothing that waits for the device is
deleted. A refused publish (`stamp_invalid`) asks the network for the node's
announce before raising — the cost may have changed (§4.2).

Distros (§5), wakes (§6), backup (§7) and propagation fetches (§8) follow in
later phases; the hello answer already carries their lists.

The pure codec modules (`rfed.constants`, `rfed.channel`, `rfed._lxmf`,
`rfed.blob`, `rfed.stamp`) work **without a running Reticulum** — only
`RFedClient`'s network methods need a live transport.

## Wire format

The v3 node-side requests are msgpack values on the link (RFed §3.3):
`/channel/publish` takes `[channel(16), post, stamp(32) | nil]` and answers
`[true]`; `/channel/pull` answers `[true, [post, …], more]`. The post itself
is the client-side RTID framing (the node never decrypts or inspects it):

```
plaintext = "RTID"(4) ‖ sender_identity_pub(64) ‖ payload   # LXMF tail or app bytes
post      = EC_encrypt(channel_identity.X25519_pub, plaintext)
stamp     = made over SHA-256(channel(16) ‖ post), LXMF's stamper at 16 rounds
post_id   = first 16 bytes of SHA-256(channel(16) ‖ post)   # the same at every node
```

A stamp is valid when `value >= cost - flexibility` (the caller's tier, §4.2
and §10); a missing stamp is worth 0, so where the node asks no more than its
flexibility, no stamp is needed.

Channels are derived deterministically from their name
(`rfed.channel.derive_channel`), so any party knowing the name can derive the
shared keypair — no registration.

## Status

Early beta (0.x). Phase 1 of the v3 port — the link, the hello, channels end
to end, and Forget me — mirrors `@reticulum/rfed` 0.11 and cross-validates
with the reference node in that repository. The RFed protocol itself is
still evolving.

Implemented with LLM assistance.

## License

EUPL-1.2, same as Dacar and reticulum-js.
