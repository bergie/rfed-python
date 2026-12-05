"""The RFed v3 device side (RFed §2, §3, §4, §10).

A device has one RFed address, ``rfed.notify`` under its alias, for wakes:
"light weight notify for light weight use" (§2). It has no inbox and no other
RFed address. Everything it asks of a node, and everything the node sends it
while connected, travels on **one link** to the node's ``rfed.link`` (§3): the
device identifies with Reticulum's link identify, sends ``/hello``, and is then
served.

    device                                      node
      | -- link request ------------------------> |
      | <---------------------------- link proof  |
      | -- identify (Reticulum's own) ----------> |
      | -- /hello ------------------------------> |
      | <-------------------------------- answer  |

The stamp cost of a channel post comes from the node's announce (§2, §4.2) —
app_data ``[name, cost | nil, version 3, backup]`` — as LXMF learns a stamp
cost: from the announce. A device refused with ``stamp_invalid`` asks the
network for the node's announce before it stamps another post (§4.2).

The client is blocking: each call opens (or reuses) the link, sends its
request and waits for the answer. Delivery of posts the node pushes on the
held link (§3.4) arrives through the ``on_message`` callback; the client's
``[true]`` answer is the proof of delivery.

Phase 1 scope (mirroring ``@reticulum/rfed`` 0.11): the link, the hello,
channels end to end, and Forget me. Distros (§5), wakes (§6), backup (§7) and
propagation fetches (§8) follow in later phases; the hello answer already
carries their lists.

This module is RNS-transport-dependent: it needs a running
:class:`RNS.Reticulum`. The pure codecs (:mod:`rfed.blob`, :mod:`rfed.channel`,
:mod:`rfed.stamp`) are testable without one.

Mirrors ``@reticulum/rfed``'s ``src/client.js``.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

import msgpack
import RNS

from rfed.blob import (
    ChannelPost,
    DecodedRawMessage,
    unwrap_channel_message,
    unwrap_raw_channel_message,
    wrap_channel_message,
    wrap_raw_channel_message,
)
from rfed.channel import delivery_hash_for, derive_channel
from rfed.constants import (
    HASH_LENGTH,
    NODE_LINK_NAME,
    PATH_CHANNEL_DELIVERY,
    PATH_CHANNEL_PULL,
    PATH_CHANNEL_PUBLISH,
    PATH_CHANNEL_SUBSCRIBE,
    PATH_CHANNEL_UNSUBSCRIBE,
    PATH_FORGET,
    PATH_HELLO,
    PROTOCOL_VERSION,
    REFUSAL_STAMP_INVALID,
    STAMP_EXPAND_ROUNDS,
)
from rfed.stamp import generate_channel_stamp

__all__ = [
    "RFedClient",
    "RFedRefused",
    "HelloAnswer",
    "DecodedPost",
    "PullPage",
    "AUTO_STAMP",
    "DEFAULT_REQUEST_TIMEOUT",
    "DEFAULT_ESTABLISH_TIMEOUT",
    "DEFAULT_PATH_TIMEOUT",
]

#: Default request round-trip timeout in seconds.
DEFAULT_REQUEST_TIMEOUT = 15.0
#: Default link establishment timeout in seconds.
DEFAULT_ESTABLISH_TIMEOUT = 15.0
#: Default path-request wait timeout in seconds. Long enough for a
#: path-response announce to traverse a few hops, short enough that a one-shot
#: CLI isn't stuck when no node is reachable.
DEFAULT_PATH_TIMEOUT = 15.0

#: Sentinel for "make the stamp from the node's announced cost" (§4.2). Pass a
#: 32-byte stamp to send one explicitly, or ``None`` to send no stamp (worth 0,
#: accepted wherever the cost less the flexibility is 0 or less, §4.2).
AUTO_STAMP = object()


class RFedRefused(Exception):
    """The node answered ``[false, reason]`` (§3.3).

    ``reason`` is the str the node gave: one of the standard refusals
    (``no_identity``, ``no_hello``, ``invalid``, ``failed``, ``stamp_invalid``,
    ``too_large``, ``is_distro``, ``not_allowed``, …).
    """

    def __init__(self, reason: Any, request: str = "") -> None:
        self.reason = reason
        self.request = request
        label = f"{request}: " if request else ""
        super().__init__(f"{label}refused: {reason}")


@dataclass
class HelloAnswer:
    """The decoded hello answer, by position (§3.2)."""

    #: 1  the device's channels here, each with its wake flag.
    channels: List[Tuple[bytes, bool]] = field(default_factory=list)
    #: 2  its Distro Addresses here, each with "the node holds this Distro's
    #:    announce" (§5.2).
    distros: List[Tuple[bytes, bool]] = field(default_factory=list)
    #: 3  its relays: wake address, and the bridge it goes through (§6.2).
    relays: List[Tuple[bytes, Optional[bytes]]] = field(default_factory=list)
    #: 4  waiting: a channel hash or Distro Address, and how many items are
    #:    queued for the device (§3.5).
    waiting: List[Tuple[bytes, int]] = field(default_factory=list)
    #: 5  LXMF messages held for its Device Address.
    lxmf_held: int = 0
    #: 6  a VIP's own stamp cost of a post (``None``: the announced cost
    #:    applies; 0: no stamp asked) (§3.2, §10).
    vip_cost: Optional[int] = None


@dataclass
class DecodedPost:
    """One decoded delivery (pushed on the link, §3.4) or pulled post.

    ``kind`` is ``"lxmf"`` for the LXMF-framed codec (``message`` holds the
    reconstructed :class:`rfed._lxmf.LxmfMessage`) and ``"raw"`` for
    application-specific inner formats (``payload`` holds the raw bytes). The
    RTID codec is client-side framing and survives — posts are opaque ``bin``
    to the node (§4.2).
    """

    kind: str
    channel_name: str
    channel_hash: bytes
    sender_identity: Any
    sender_pub: bytes
    message: Optional[Any] = None
    source_hash: Optional[bytes] = None
    signature_valid: Optional[bool] = None
    payload: Optional[bytes] = None


@dataclass
class PullPage:
    """One page of a ``/channel/pull`` answer (§4.4, §3.5)."""

    posts: List[bytes]
    more: bool


def _hex(b: bytes) -> str:
    return bytes(b).hex()


class _NodeAnnounceWatcher:
    """Captures the node's ``rfed.link`` announce app_data (§2, §4.2).

    The announced app_data is ``[name, cost | nil, version 3, backup]``: the
    cost of a post (the cost a device stamps at, §4.2), whether the node takes
    backup registrations, and the protocol version. Reticulum's
    :class:`RNS.Identity.recall_app_data` is the documented path for the last
    heard announce; the handler keeps it current afterwards, including for
    path-response announces (the ones a device asks for after a
    ``stamp_invalid``, §4.2).
    """

    aspect_filter = NODE_LINK_NAME
    receive_path_responses = True

    def __init__(self, client: "RFedClient") -> None:
        self._client = client

    # RNS dispatches by the callback's parameter count: exactly these four
    # named parameters (it calls with keywords on 1.6.x).
    def received_announce(self, destination_hash, announced_identity, app_data, announce_packet_hash=None) -> None:
        self._client._apply_node_app_data(destination_hash, app_data)


class RFedClient:
    """The RFed v3 device client (§2, §3, §4).

    Parameters
    ----------
    identity:
        The device's own identity; its ``lxmf.delivery`` hash is the Device
        Address (§1).
    rns:
        The Reticulum instance whose transport routes packets. A running
        :class:`RNS.Reticulum` is assumed for all network operations; the
        argument is accepted for symmetry with the rest of the package and for
        future use, and may be ``None`` in tests that fake the transport.
    """

    def __init__(self, identity: RNS.Identity, rns: Any = None) -> None:
        self.identity = identity
        self.rns = rns
        #: Cached channel derivations: channel name → derivation entry
        #: (``identity``, ``channel_hash``, ``delivery_hash``).
        self.channels: Dict[str, Dict[str, Any]] = {}
        #: Channels subscribed as raw (non-LXMF); their posts decode via
        #: :func:`rfed.blob.unwrap_raw_channel_message`.
        self.raw_channels: set = set()
        #: The node's announce app_data, once heard: ``[name, cost, 3, backup]``
        #: (§2).
        self.node_app_data: Optional[list] = None
        #: The node hash this client is connected to.
        self.node_hash: Optional[bytes] = None
        #: Callback for each decoded delivery (pushed on the link, §3.4).
        self.on_message: Optional[Callable[[DecodedPost], None]] = None
        #: The held link (§3.4), once :meth:`connect` has succeeded.
        self.link: Optional[RNS.Link] = None
        #: Whether a hello has been answered ``true`` on this link (§3.2).
        self.hello_done = False
        self._out_dest: Optional[RNS.Destination] = None
        self._announce_handler: Optional[_NodeAnnounceWatcher] = None

    # -- channel cache ------------------------------------------------------

    def channel(self, name: str) -> Dict[str, Any]:
        """A channel's derived identity, channel hash, and delivery hash.

        Cached view of the derivation, for callers that build their own
        ``inner_blob`` (e.g. Dacar's compact Delta format, §11.1) and send it
        via :meth:`publish_raw`.
        """
        return self._channel(name)

    def _channel(self, name: str) -> Dict[str, Any]:
        """Resolve (and cache) a channel's derived identity and hashes."""
        cached = self.channels.get(name)
        if cached:
            return cached
        identity, channel_hash = derive_channel(name)
        entry = {
            "identity": identity,
            "channel_hash": channel_hash,
            "delivery_hash": delivery_hash_for(identity),
        }
        self.channels[name] = entry
        return entry

    def _channel_by_hash(self, channel_hash: bytes) -> Optional[Dict[str, Any]]:
        """Look up a cached channel derivation by its channel hash."""
        needle = _hex(channel_hash)
        for name, entry in self.channels.items():
            if _hex(entry["channel_hash"]) == needle:
                return {**entry, "name": name}
        return None

    # -- the node's announce (§2) -------------------------------------------

    def stamp_cost(self) -> Optional[int]:
        """The node's announced stamp cost of a post (§2, §4.2).

        ``None`` when not yet heard, or when the node asks none (``nil`` in the
        announce). A missing stamp is worth 0, so wherever the announced cost
        less the node's flexibility is 0 or less, no stamp is needed (§4.2).
        """
        if not self.node_app_data:
            return None
        cost = self.node_app_data[1]
        return cost if isinstance(cost, int) and not isinstance(cost, bool) else None

    def node_backup(self) -> Optional[bool]:
        """Whether the node takes backup registrations (§2, §7.1); ``None`` when not yet heard."""
        if not self.node_app_data:
            return None
        return self.node_app_data[3] is True

    def node_name(self) -> Optional[bytes]:
        """The node's announced display name (§2); ``None`` when not yet heard."""
        if not self.node_app_data:
            return None
        return self.node_app_data[0]

    def _apply_node_app_data(self, node_hash: Any, app_data: Any) -> None:
        """Decode and keep a v3 announce app_data of this client's node."""
        if app_data is None or self.node_hash is None:
            return
        if _hex(bytes(node_hash)) != _hex(self.node_hash):
            return
        try:
            decoded = msgpack.unpackb(bytes(app_data), raw=False)
        except Exception:
            # Not a v3 announce: a device of this standard uses only nodes
            # that announce 3 (§11.1).
            return
        if (
            isinstance(decoded, list)
            and len(decoded) >= 4
            and decoded[2] == PROTOCOL_VERSION
        ):
            self.node_app_data = decoded

    def _watch_node_announce(self, node_hash: bytes) -> None:
        """Watch the node's ``rfed.link`` announce for its app_data (§2)."""
        if self._announce_handler is None:
            self._announce_handler = _NodeAnnounceWatcher(self)
            RNS.Transport.register_announce_handler(self._announce_handler)
        self.node_hash = bytes(node_hash)
        self.node_app_data = None
        # The announce the client is connecting to may already be in the cache.
        self._apply_node_app_data(node_hash, RNS.Identity.recall_app_data(node_hash))

    # -- RNS link/request helpers (blocking) --------------------------------

    def _ensure_path(self, destination_hash: bytes, *, timeout: float = DEFAULT_PATH_TIMEOUT) -> None:
        """Ensure a transport path to ``destination_hash`` before linking.

        RNS's :class:`RNS.Link` does **not** automatically request a path when
        none is known: a LINKREQUEST addressed to a destination with no route
        is broadcast and silently dropped by multi-hop peers, so the link
        times out. Raises :class:`TimeoutError` if none is found within
        ``timeout`` — a clearer error than the subsequent link-establishment
        timeout.
        """
        if not RNS.Transport.await_path(bytes(destination_hash), timeout=timeout):
            raise TimeoutError(
                f"no path to {_hex(destination_hash)} could be resolved "
                f"within {timeout:.0f}s (is the rfed node announcing and reachable?)"
            )

    def _establish_link(self, destination: RNS.Destination, *, timeout: float = DEFAULT_ESTABLISH_TIMEOUT) -> RNS.Link:
        """Open an RNS Link to ``destination`` and block until ACTIVE."""
        self._ensure_path(destination.hash)
        ready = threading.Event()
        result: Dict[str, Any] = {}

        def on_established(link: RNS.Link) -> None:
            result["link"] = link
            ready.set()

        link = RNS.Link(destination, established_callback=on_established)
        if not ready.wait(timeout) or result.get("link") is None:
            raise TimeoutError(f"rfed link to {_hex(destination.hash)} not established")
        return result["link"]

    def _request(self, link: RNS.Link, path: str, data: Any, *, timeout: float = DEFAULT_REQUEST_TIMEOUT) -> Any:
        """Send an RNS request on an established link and block for the response.

        Returns the response data, or ``None`` on failure/timeout. RNS already
        msgpack-unpacks the response into a Python object — the client must
        decode that object directly, never unpack it again.
        """
        if getattr(link, "status", None) != RNS.Link.ACTIVE:
            return None
        box: Dict[str, Any] = {}
        done = threading.Event()

        def on_response(receipt: Any) -> None:
            box["response"] = getattr(receipt, "response", None)
            done.set()

        def on_failed(receipt: Any) -> None:
            done.set()

        sent = link.request(
            path,
            data,
            response_callback=on_response,
            failed_callback=on_failed,
            timeout=timeout,
        )
        if sent is False:
            return None
        if not done.wait(timeout + 2.0):
            return None
        return box.get("response")

    @staticmethod
    def _check(answer: Any, request: str) -> Any:
        """Decode a standard answer: ``[true, ...]``, or refuse (§3.3)."""
        if not (isinstance(answer, (list, tuple)) and answer and answer[0] is True):
            reason = answer[1] if isinstance(answer, (list, tuple)) and len(answer) > 1 else answer
            raise RFedRefused(reason, request=request)
        return answer

    # -- connecting (§3.1) ---------------------------------------------------

    def connect(self, node_hash: bytes, *, timeout: float = DEFAULT_PATH_TIMEOUT) -> None:
        """Open the link to the node's ``rfed.link`` (§3.1).

        LINKREQUEST, proof, and Reticulum's link identify with the device's own
        identity. Registers the delivery handler the node's pushes arrive on
        (§3.3) and starts watching the node's announce for its app_data (§2).
        Does not send the hello — call :meth:`hello`.
        """
        if self.link is not None and getattr(self.link, "status", None) == RNS.Link.ACTIVE:
            return
        node_hash = bytes(node_hash)
        self._watch_node_announce(node_hash)
        # A device connects after hearing the announce; when it is in flight,
        # wait for the path (and with it the identity) it carries.
        self._ensure_path(node_hash, timeout=timeout)
        node_identity = RNS.Identity.recall(node_hash)
        if node_identity is None:
            raise ValueError(
                f"rfed node identity unknown for {_hex(node_hash)}; wait for its announce"
            )
        dest = RNS.Destination(
            node_identity, RNS.Destination.OUT, RNS.Destination.SINGLE, "rfed", "link"
        )
        # The node's pushes (/channel/delivery, later /lxmf/delivery) arrive on
        # this link and dispatch against the destination's request handlers
        # (§3.3). RNS matches an inbound request on an initiated link against
        # the destination the link was made from, so the handler is registered
        # before the link is created.
        dest.register_request_handler(
            PATH_CHANNEL_DELIVERY, self._handle_delivery_push, allow=RNS.Destination.ALLOW_ALL
        )
        link = self._establish_link(dest)
        # §3.1: the device identifies with Reticulum's link identify, using the
        # identity its Device Address is made from.
        link.identify(self.identity)
        link.set_link_closed_callback(self._on_link_closed)
        self._out_dest = dest
        self.link = link

    def _on_link_closed(self, link: Any) -> None:
        """The link is gone: the session starts over (§3.4)."""
        if link is self.link:
            self.link = None
        self.hello_done = False

    # -- the hello (§3.2) ----------------------------------------------------

    def hello(self, active: bool = True, since: Optional[int] = None, *, timeout: float = DEFAULT_REQUEST_TIMEOUT) -> HelloAnswer:
        """Send the hello (§3.2) and decode the answer.

        The device sends nothing else until the hello is answered (§3.1).
        ``active=False`` keeps the registration silent (the backup
        registration, §7.1); ``since`` is given with the hello that activates a
        backup registration (§7.3) and ``None`` at any other time.
        """
        if self.link is None:
            raise RuntimeError("connect() first")
        answer = self._request(self.link, PATH_HELLO, [active, since], timeout=timeout)
        checked = self._check(answer, "hello")
        if not (isinstance(checked, (list, tuple)) and len(checked) == 7):
            raise RFedRefused("invalid", request="hello")
        self.hello_done = True
        return HelloAnswer(
            channels=list(checked[1] or []),
            distros=list(checked[2] or []),
            relays=list(checked[3] or []),
            waiting=list(checked[4] or []),
            lxmf_held=checked[5] if isinstance(checked[5], int) else 0,
            vip_cost=checked[6] if isinstance(checked[6], int) and not isinstance(checked[6], bool) else None,
        )

    def _require_session(self) -> RNS.Link:
        """The held, hello'd link everything else travels on (§3.1, §3.2)."""
        if self.link is None:
            raise RuntimeError("connect() first")
        if not self.hello_done:
            raise RuntimeError("hello() first")
        return self.link

    # -- subscribing (§4.1) ---------------------------------------------------

    def subscribe(self, channel_name: str, wake: bool = False, *, timeout: float = DEFAULT_REQUEST_TIMEOUT) -> bool:
        """``/channel/subscribe``: make this device a subscriber of the channel
        at the node, or change its wake flag (§4.1).

        ``wake=True`` means: wake me for a post I could not be given live
        (§6.1) — only meaningful for devices with relays registered (§6.2).
        """
        channel_hash = self._channel(channel_name)["channel_hash"]
        answer = self._request(
            self._require_session(), PATH_CHANNEL_SUBSCRIBE, [channel_hash, wake], timeout=timeout
        )
        self._check(answer, "subscribe")
        return True

    def unsubscribe(self, channel_name: str, *, timeout: float = DEFAULT_REQUEST_TIMEOUT) -> bool:
        """``/channel/unsubscribe`` (§4.1). ``[true]`` also when there was nothing to end."""
        channel_hash = self._channel(channel_name)["channel_hash"]
        answer = self._request(
            self._require_session(), PATH_CHANNEL_UNSUBSCRIBE, channel_hash, timeout=timeout
        )
        self._check(answer, "unsubscribe")
        self.raw_channels.discard(channel_name)
        return True

    def subscribe_raw(self, channel_name: str, wake: bool = False, *, timeout: float = DEFAULT_REQUEST_TIMEOUT) -> bool:
        """Subscribe and mark the channel raw (non-LXMF): incoming posts decode
        via the raw path (the wire protocol is identical — posts are opaque to
        the node, §4.2)."""
        ok = self.subscribe(channel_name, wake, timeout=timeout)
        if ok:
            self.raw_channels.add(channel_name)
        return ok

    # -- posting (§4.2) -------------------------------------------------------

    def publish(self, channel_name: str, lxm_message: Any, stamp: Any = AUTO_STAMP, *, timeout: float = DEFAULT_REQUEST_TIMEOUT) -> bool:
        """``/channel/publish``: post an LXMF message to a channel (§4.2).

        The post is the EC-encrypted RTID envelope alone (posts are opaque
        ``bin`` to the node). ``stamp``: :data:`AUTO_STAMP` makes the stamp from
        the node's announced cost (§4.2) when the announced cost is above 0; an
        explicit 32-byte stamp is sent as given; ``None`` sends no stamp —
        worth 0, accepted wherever the node asks no more than its flexibility
        (§4.2).

        A ``stamp_invalid`` refusal asks the network for the node's announce
        before raising: the cost may have changed (§4.2).
        """
        channel = self._channel(channel_name)
        sender_delivery_hash = delivery_hash_for(self.identity)
        wrapped = wrap_channel_message(
            channel_identity=channel["identity"],
            sender_identity=self.identity,
            sender_lxm_delivery_hash=sender_delivery_hash,
            lxm_message=lxm_message,
        )
        return self.publish_post(channel_name, wrapped.inner_blob, stamp=stamp, timeout=timeout)

    def publish_raw(self, channel_name: str, payload: bytes, stamp: Any = AUTO_STAMP, *, timeout: float = DEFAULT_REQUEST_TIMEOUT) -> bool:
        """``/channel/publish`` with a raw (non-LXMF) payload (§4.2).

        The RTID prelude carries the sender key; no LXMF envelope. The
        application payload is self-describing and self-authenticating.
        """
        channel = self._channel(channel_name)
        wrapped = wrap_raw_channel_message(
            channel_identity=channel["identity"],
            sender_identity=self.identity,
            payload=payload,
        )
        return self.publish_post(channel_name, wrapped.inner_blob, stamp=stamp, timeout=timeout)

    def publish_post(self, channel_name: str, post: bytes, stamp: Any = AUTO_STAMP, *, timeout: float = DEFAULT_REQUEST_TIMEOUT) -> bool:
        """Send one already-framed post with its stamp (§4.2).

        The post is the content; the stamp is made and checked with LXMF's own
        stamper over ``channel (16) followed by post`` (§4.2). Use this for
        application-specific inner formats built through
        :func:`rfed.blob.wrap_raw_channel_message` or the caller's own codec.
        """
        link = self._require_session()
        channel = self._channel(channel_name)
        if stamp is AUTO_STAMP:
            # Auto-stamp: the device stamps at the announced cost (§4.2).
            cost = self.stamp_cost()
            if cost is not None and cost > 0:
                stamp = generate_channel_stamp(
                    channel["channel_hash"], post, cost, STAMP_EXPAND_ROUNDS
                )[0]
            else:
                stamp = None
        answer = self._request(
            link,
            PATH_CHANNEL_PUBLISH,
            [channel["channel_hash"], bytes(post), stamp],
            timeout=timeout,
        )
        try:
            self._check(answer, "publish")
        except RFedRefused as refused:
            if refused.reason == REFUSAL_STAMP_INVALID:
                # The cost may have changed: ask the network for the announce
                # (§4.2). The next stamp is made from the newer cost.
                RNS.Transport.request_path(self.node_hash)
            raise
        return True

    # -- pulling (§4.4, §3.5) -------------------------------------------------

    def pull(self, channel_name: str, *, timeout: float = DEFAULT_REQUEST_TIMEOUT) -> PullPage:
        """``/channel/pull``: one page of this device's queued posts for the
        channel. Repeat while ``more`` is true (§3.5).

        A page that holds anything rides a Reticulum Resource (§3.5); RNS
        reassembles it before the answer reaches the caller. The caller need
        not be subscribed any longer (§4.4).
        """
        channel_hash = self._channel(channel_name)["channel_hash"]
        answer = self._request(
            self._require_session(), PATH_CHANNEL_PULL, channel_hash, timeout=timeout
        )
        checked = self._check(answer, "pull")
        posts = [bytes(post) for post in (checked[1] or [])]
        return PullPage(posts=posts, more=checked[2] is True)

    def pull_all(self, channel_name: str, *, timeout: float = DEFAULT_REQUEST_TIMEOUT) -> int:
        """Pull and decode every queued post of a channel, until the queue is
        empty. Returns the number of posts decoded."""
        total = 0
        while True:
            page = self.pull(channel_name, timeout=timeout)
            for post in page.posts:
                self._decode_post(channel_name, post)
                total += 1
            if not page.more:
                break
        return total

    # -- forget me (§3.6) -----------------------------------------------------

    def forget(self, *, timeout: float = DEFAULT_REQUEST_TIMEOUT) -> bool:
        """``/forget``: ends everything this device has registered at the node,
        at once. Nothing that waits is deleted (§3.6)."""
        link = self.link
        if link is None:
            raise RuntimeError("connect() first")
        answer = self._request(link, PATH_FORGET, None, timeout=timeout)
        self.hello_done = False
        self._check(answer, "forget")
        return True

    # -- live delivery (§3.4) -------------------------------------------------

    def _handle_delivery_push(self, path: str, data: Any, request_id: Any, link_id: Any, remote_identity: Any, requested_at: Any) -> list:
        """A push the node sent on the held link (§3.4, §3.3).

        The device's ``[true]`` is the proof of delivery. Anything else means
        the item was not delivered, and the node goes on as if the device held
        no link. The device refuses with the node's own reasons: ``failed``
        when it cannot keep the item, ``invalid`` when the data is not what
        this standard describes (§3.4).
        """
        if not (isinstance(data, (list, tuple)) and len(data) == 2):
            return [False, "invalid"]
        channel_hash, post = data
        if not (
            isinstance(channel_hash, (bytes, bytearray))
            and len(channel_hash) == HASH_LENGTH
            and isinstance(post, (bytes, bytearray))
        ):
            return [False, "invalid"]
        channel = self._channel_by_hash(bytes(channel_hash))
        if channel is None:
            # A channel we are not subscribed to (an entry left from a
            # subscription that ended, §3.2). Keep nothing.
            return [False, "failed"]
        try:
            self._decode_post(channel["name"], bytes(post))
            return [True]
        except Exception:
            return [False, "failed"]

    def _decode_post(self, channel_name: str, post: bytes) -> None:
        """Decode one post with the channel's codec and hand it to ``on_message``."""
        channel = self.channels.get(channel_name)
        if channel is None:
            return
        channel_hash = channel["channel_hash"]
        callback = self.on_message
        if channel_name in self.raw_channels:
            decoded: DecodedRawMessage = unwrap_raw_channel_message(
                inner_blob=post, channel_identity=channel["identity"]
            )
            if callback is not None:
                callback(
                    DecodedPost(
                        kind="raw",
                        channel_name=channel_name,
                        channel_hash=channel_hash,
                        sender_identity=decoded.sender_identity,
                        sender_pub=decoded.sender_pub,
                        payload=decoded.payload,
                    )
                )
            return
        decoded = unwrap_channel_message(
            inner_blob=post,
            channel_identity=channel["identity"],
            channel_delivery_hash=channel["delivery_hash"],
        )
        if callback is not None:
            callback(
                DecodedPost(
                    kind="lxmf",
                    channel_name=channel_name,
                    channel_hash=channel_hash,
                    sender_identity=decoded.sender_identity,
                    sender_pub=decoded.sender_pub,
                    message=decoded.message,
                    source_hash=decoded.source_hash,
                    signature_valid=decoded.signature_valid,
                )
            )

    # -- closing --------------------------------------------------------------

    def close(self) -> None:
        """Close the link. A device whose registration has nothing in it ends
        at the node (§3.6, §10)."""
        if self._announce_handler is not None:
            try:
                RNS.Transport.deregister_announce_handler(self._announce_handler)
            except Exception:
                pass
            self._announce_handler = None
        self.hello_done = False
        self.node_hash = None
        self.node_app_data = None
        if self.link is not None:
            try:
                self.link.teardown()
            except Exception:
                pass
            self.link = None
        self._out_dest = None
