"""Tests for the RFed v3 device client (:class:`rfed.client.RFedClient`).

The v3 device side is one link to the node's ``rfed.link`` (§3): connect,
identify, ``/hello``, then subscribe / publish / pull / forget as requests on
that link, with the node's pushes (``/channel/delivery``) answered ``[true]``
as the proof of delivery (§3.4).

These tests fake the RNS surface (``RNS.Destination``, ``RNS.Link``,
``RNS.Transport``, ``RNS.Identity.recall*``) so the real client's request
shaping, answer decoding and delivery dispatch run end-to-end without a live
Reticulum. RNS's request machinery already msgpack-unpacks responses, so the
fakes hand the client already-unpacked Python objects — the same contract the
v1 suite relied on.
"""

from __future__ import annotations

import threading
import unittest
from unittest.mock import patch

import msgpack
import RNS

from rfed._lxmf import LxmfMessage
from rfed.blob import unwrap_raw_channel_message, wrap_raw_channel_message
from rfed.channel import derive_channel
from rfed.client import (
    RFedClient,
    RFedRefused,
    HelloAnswer,
    PullPage,
)
from rfed.constants import (
    PATH_CHANNEL_DELIVERY,
    PATH_CHANNEL_PULL,
    PATH_CHANNEL_PUBLISH,
    PATH_CHANNEL_SUBSCRIBE,
    PATH_CHANNEL_UNSUBSCRIBE,
    PATH_FORGET,
    PATH_HELLO,
    PROTOCOL_VERSION,
)

NODE_HASH = b"\x07" * 16
CHANNEL = "dacar.policy.v1"

_ANNOUNCE_DATA = [b"test node", 8, PROTOCOL_VERSION, True]

_HELLO_OK = [True, [], [], [], [], 0, None]


class _FakeDestination:
    """Mimics the ``RNS.Destination`` surface the client uses."""

    def __init__(self, identity, direction, target, *aspects):
        self.identity = identity
        self.hash = NODE_HASH
        self.request_handlers = {}

    def register_request_handler(self, path, response_generator=None, allow=None, **_kw):
        self.request_handlers[path] = response_generator


class _FakeReceipt:
    def __init__(self, response):
        self.response = response


class _FakeLink:
    """Mimics the ``RNS.Link`` surface: identify, request, closed callback.

    Responses come from a per-path script: each entry is a single value or a
    list of values served in sequence (``None`` means the request fails).
    """

    def __init__(self, script):
        self.status = RNS.Link.ACTIVE
        self.script = script
        self.identified_with = None
        self.closed_callback = None
        self.sent = []  # (path, data)

    def identify(self, identity):
        self.identified_with = identity

    def set_link_closed_callback(self, callback):
        self.closed_callback = callback

    def request(self, path, data=None, response_callback=None, failed_callback=None, timeout=None):
        self.sent.append((path, data))
        responses = self.script.get(path)
        response = None
        if responses:
            response = responses.pop(0)

        def _emit():
            if response is not None and response_callback is not None:
                response_callback(_FakeReceipt(response))
            elif response is None and failed_callback is not None:
                failed_callback(_FakeReceipt(None))

        # Fire on a thread so the blocking _request waiter actually waits.
        threading.Thread(target=_emit, daemon=True).start()
        return object()  # truthy: the request "was sent"


class _FakeTransport:
    """Mimics the ``RNS.Transport`` surface used on the publish path."""

    def __init__(self):
        self.path_requests = []

    def request_path(self, destination_hash, *args, **kwargs):
        self.path_requests.append(bytes(destination_hash))
        return True


def _connect_client(client, script, *, announce=_ANNOUNCE_DATA):
    """Drive connect() against the fakes; returns the fake link."""
    link = _FakeLink(script)
    node_identity = RNS.Identity()

    def fake_link(destination, established_callback=None, **_kw):
        if established_callback is not None:
            established_callback(link)
        return link

    with patch("rfed.client.RNS.Transport.await_path", return_value=True), \
         patch("rfed.client.RNS.Identity.recall", return_value=node_identity), \
         patch("rfed.client.RNS.Identity.recall_app_data", create=True,
               return_value=msgpack.packb(announce) if announce else None), \
         patch("rfed.client.RNS.Transport.register_announce_handler"), \
         patch("rfed.client.RNS.Destination", side_effect=_FakeDestination), \
         patch("rfed.client.RNS.Link", side_effect=fake_link):
        client.connect(NODE_HASH)
    return link


def _connected_client(script, *, announce=_ANNOUNCE_DATA):
    """A client taken through connect() + hello() against the fake stack."""
    script.setdefault(PATH_HELLO, [_HELLO_OK])
    client = RFedClient(RNS.Identity(), rns=None)
    link = _connect_client(client, script, announce=announce)
    client.hello()
    return client, link


class TestAnnounceAppData(unittest.TestCase):
    """The node's announce app_data is the source of the stamp cost (§2, §4.2)."""

    def test_stamp_cost_from_announce(self):
        client = RFedClient(RNS.Identity(), rns=None)
        client._apply_node_app_data(NODE_HASH, msgpack.packb(_ANNOUNCE_DATA))
        self.assertIsNone(client.stamp_cost())  # not connected: node unknown

        client.node_hash = NODE_HASH
        client.node_app_data = None
        client._apply_node_app_data(NODE_HASH, msgpack.packb(_ANNOUNCE_DATA))
        self.assertEqual(client.stamp_cost(), 8)
        self.assertTrue(client.node_backup())
        self.assertEqual(client.node_name(), b"test node")

    def test_nil_cost_means_no_stamp(self):
        client = RFedClient(RNS.Identity(), rns=None)
        client.node_hash = NODE_HASH
        client._apply_node_app_data(NODE_HASH, msgpack.packb([b"n", None, 3, False]))
        self.assertIsNone(client.stamp_cost())
        self.assertFalse(client.node_backup())

    def test_non_v3_announce_is_ignored(self):
        """A device of this standard uses only nodes that announce 3 (§11.1)."""
        client = RFedClient(RNS.Identity(), rns=None)
        client.node_hash = NODE_HASH
        client._apply_node_app_data(NODE_HASH, msgpack.packb([b"old", 8, 2, False]))
        self.assertIsNone(client.node_app_data)
        self.assertIsNone(client.stamp_cost())

    def test_other_nodes_are_ignored(self):
        client = RFedClient(RNS.Identity(), rns=None)
        client.node_hash = NODE_HASH
        client._apply_node_app_data(b"\x09" * 16, msgpack.packb(_ANNOUNCE_DATA))
        self.assertIsNone(client.node_app_data)


class TestConnect(unittest.TestCase):
    """connect() opens the one link and identifies (§3.1)."""

    def test_connect_identifies_and_registers_delivery_handler(self):
        client = RFedClient(RNS.Identity(), rns=None)
        link = _connect_client(client, {})
        self.assertIs(client.link, link)
        self.assertIs(link.identified_with, client.identity)
        self.assertIsNotNone(client._out_dest.request_handlers.get(PATH_CHANNEL_DELIVERY))

    def test_connect_seeds_stamp_cost_from_recall(self):
        client = RFedClient(RNS.Identity(), rns=None)
        _connect_client(client, {})
        self.assertEqual(client.stamp_cost(), 8)
        self.assertEqual(client.node_hash, NODE_HASH)

    def test_connect_without_identity_raises(self):
        client = RFedClient(RNS.Identity(), rns=None)
        with patch("rfed.client.RNS.Transport.await_path", return_value=True), \
             patch("rfed.client.RNS.Identity.recall", return_value=None), \
             patch("rfed.client.RNS.Identity.recall_app_data", create=True, return_value=None), \
             patch("rfed.client.RNS.Transport.register_announce_handler"):
            with self.assertRaisesRegex(ValueError, "identity unknown"):
                client.connect(NODE_HASH)


class TestHello(unittest.TestCase):
    """The hello opens the session (§3.2)."""

    def test_hello_sends_active_hello_and_decodes_answer(self):
        script = {
            PATH_HELLO: [[
                True,
                [[b"\x01" * 16, True]],
                [[b"\x02" * 16, True]],
                [[b"\x03" * 16, b"\x04" * 16]],
                [[b"\x01" * 16, 3]],
                5,
                None,
            ]],
        }
        client = RFedClient(RNS.Identity(), rns=None)
        link = _connect_client(client, script)
        answer = client.hello()
        self.assertIsInstance(answer, HelloAnswer)
        self.assertEqual(answer.channels, [[b"\x01" * 16, True]])
        self.assertEqual(answer.distros, [[b"\x02" * 16, True]])
        self.assertEqual(answer.relays, [[b"\x03" * 16, b"\x04" * 16]])
        self.assertEqual(answer.waiting, [[b"\x01" * 16, 3]])
        self.assertEqual(answer.lxmf_held, 5)
        self.assertIsNone(answer.vip_cost)
        self.assertTrue(client.hello_done)
        self.assertEqual(link.sent[0], (PATH_HELLO, [True, None]))

    def test_hello_with_since_and_silent(self):
        script = {PATH_HELLO: [[True, [], [], [], [], 0, 12]]}
        client = RFedClient(RNS.Identity(), rns=None)
        link = _connect_client(client, script)
        answer = client.hello(active=False, since=3600)
        self.assertEqual(answer.vip_cost, 12)
        self.assertEqual(link.sent[0], (PATH_HELLO, [False, 3600]))

    def test_hello_refusal_raises(self):
        client = RFedClient(RNS.Identity(), rns=None)
        _connect_client(client, {PATH_HELLO: [[False, "no_backup"]]})
        with self.assertRaises(RFedRefused) as ctx:
            client.hello()
        self.assertEqual(ctx.exception.reason, "no_backup")
        self.assertFalse(client.hello_done)

    def test_requests_before_hello_are_rejected_client_side(self):
        """§3.1 rule 5 mirrored locally: nothing before the hello is answered."""
        client = RFedClient(RNS.Identity(), rns=None)
        _link = _connect_client(client, {})
        with self.assertRaisesRegex(RuntimeError, "hello"):
            client.subscribe(CHANNEL)
        with self.assertRaisesRegex(RuntimeError, "hello"):
            client.pull(CHANNEL)
        with self.assertRaisesRegex(RuntimeError, "hello"):
            client.publish_post(CHANNEL, b"x")
        # But /forget is a before-hello request (§3.2) and needs only the link.


class TestChannels(unittest.TestCase):
    """subscribe / unsubscribe / publish / pull on the held link (§4)."""

    def test_subscribe_sends_channel_and_wake(self):
        script = {PATH_CHANNEL_SUBSCRIBE: [[True]]}
        client, link = _connected_client(script)
        self.assertTrue(client.subscribe(CHANNEL, wake=True))
        path, data = link.sent[-1]
        self.assertEqual(path, PATH_CHANNEL_SUBSCRIBE)
        self.assertEqual(data[0], client.channel(CHANNEL)["channel_hash"])
        self.assertIs(data[1], True)

    def test_subscribe_refusal_raises(self):
        script = {PATH_CHANNEL_SUBSCRIBE: [[False, "not_allowed"]]}
        client, _link = _connected_client(script)
        with self.assertRaises(RFedRefused) as ctx:
            client.subscribe(CHANNEL)
        self.assertEqual(ctx.exception.reason, "not_allowed")

    def test_unsubscribe_sends_bare_hash(self):
        script = {PATH_CHANNEL_UNSUBSCRIBE: [[True]]}
        client, link = _connected_client(script)
        self.assertTrue(client.unsubscribe(CHANNEL))
        path, data = link.sent[-1]
        self.assertEqual(path, PATH_CHANNEL_UNSUBSCRIBE)
        self.assertEqual(data, client.channel(CHANNEL)["channel_hash"])

    def test_publish_auto_stamps_at_announced_cost(self):
        """§4.2: the device stamps at the announced cost when it is above 0."""
        script = {PATH_CHANNEL_PUBLISH: [[True]]}
        client, link = _connected_client(script)
        lxm = LxmfMessage(content=b"hello post", title=b"t")
        self.assertTrue(client.publish(CHANNEL, lxm))
        path, data = link.sent[-1]
        self.assertEqual(path, PATH_CHANNEL_PUBLISH)
        channel_hash, post, stamp = data
        self.assertEqual(channel_hash, client.channel(CHANNEL)["channel_hash"])
        self.assertIsInstance(post, bytes)
        self.assertIsInstance(stamp, bytes)
        self.assertEqual(len(stamp), 32)

    def test_publish_without_announce_sends_no_stamp(self):
        """No announce heard → cost unknown → stamp nil (worth 0, §4.2)."""
        script = {PATH_CHANNEL_PUBLISH: [[True]]}
        client, link = _connected_client(script, announce=None)
        lxm = LxmfMessage(content=b"unstamped", title=b"t")
        self.assertTrue(client.publish(CHANNEL, lxm))
        _path, (_h, _p, stamp) = link.sent[-1]
        self.assertIsNone(stamp)

    def test_publish_nil_stamp_accepted_where_no_cost_is_asked(self):
        script = {PATH_CHANNEL_PUBLISH: [[True]]}
        client, link = _connected_client(script)
        lxm = LxmfMessage(content=b"nil stamp", title=b"t")
        self.assertTrue(client.publish(CHANNEL, lxm, stamp=None))
        _path, (_h, _p, stamp) = link.sent[-1]
        self.assertIsNone(stamp)

    def test_publish_refusal_stamp_invalid_asks_for_announce(self):
        """§4.2: on stamp_invalid the device asks the network for the announce."""
        script = {PATH_CHANNEL_PUBLISH: [[False, "stamp_invalid"]]}
        client, _link = _connected_client(script)
        transport = _FakeTransport()
        lxm = LxmfMessage(content=b"stale cost", title=b"t")
        with patch("rfed.client.RNS.Transport", transport):
            with self.assertRaises(RFedRefused) as ctx:
                client.publish(CHANNEL, lxm)
        self.assertEqual(ctx.exception.reason, "stamp_invalid")
        self.assertEqual(transport.path_requests, [NODE_HASH])

    def test_publish_raw_carries_rtid_prelude_and_payload(self):
        script = {PATH_CHANNEL_PUBLISH: [[True]]}
        client, link = _connected_client(script)
        self.assertTrue(client.publish_raw(CHANNEL, b"dacar delta bytes"))
        _path, (_h, post, _s) = link.sent[-1]
        decoded = unwrap_raw_channel_message(
            inner_blob=post, channel_identity=client.channel(CHANNEL)["identity"]
        )
        self.assertEqual(decoded.payload, b"dacar delta bytes")

    def test_pull_decodes_page(self):
        post_a, post_b = b"post-a", b"post-b"
        script = {
            PATH_CHANNEL_PULL: [[True, [post_a, post_b], True], [True, [], False]],
        }
        client, link = _connected_client(script)
        page = client.pull(CHANNEL)
        self.assertIsInstance(page, PullPage)
        self.assertEqual(page.posts, [post_a, post_b])
        self.assertTrue(page.more)
        page2 = client.pull(CHANNEL)
        self.assertEqual(page2.posts, [])
        self.assertFalse(page2.more)
        self.assertEqual(link.sent[-1][0], PATH_CHANNEL_PULL)

    def test_pull_refusal_raises(self):
        script = {PATH_CHANNEL_PULL: [[False, "failed"]]}
        client, _link = _connected_client(script)
        with self.assertRaises(RFedRefused):
            client.pull(CHANNEL)

    def test_forget_sends_nil_and_ends_the_session(self):
        script = {PATH_FORGET: [[True]]}
        client, link = _connected_client(script)
        self.assertTrue(client.forget())
        self.assertEqual(link.sent[-1], (PATH_FORGET, None))
        self.assertFalse(client.hello_done)
        # And nothing but /forget (and /hello) is served until the next hello.
        with self.assertRaisesRegex(RuntimeError, "hello"):
            client.pull(CHANNEL)


class TestLiveDelivery(unittest.TestCase):
    """The node's pushes arrive as requests on the held link (§3.4)."""

    @staticmethod
    def _handler(client):
        return client._out_dest.request_handlers[PATH_CHANNEL_DELIVERY]

    def _raw_post(self, client, payload=b"delta bytes"):
        return wrap_raw_channel_message(
            channel_identity=client.channel(CHANNEL)["identity"],
            sender_identity=client.identity,
            payload=payload,
        ).inner_blob

    def test_push_to_known_raw_channel_is_decoded_and_proven(self):
        client, _link = _connected_client({PATH_CHANNEL_SUBSCRIBE: [[True]]})
        client.subscribe_raw(CHANNEL)
        post = self._raw_post(client)
        received = []
        client.on_message = received.append
        answer = self._handler(client)(
            PATH_CHANNEL_DELIVERY,
            [client.channel(CHANNEL)["channel_hash"], post],
            None, None, None, None,
        )
        self.assertEqual(answer, [True])
        self.assertEqual(len(received), 1)
        decoded = received[0]
        self.assertEqual(decoded.kind, "raw")
        self.assertEqual(decoded.payload, b"delta bytes")
        self.assertEqual(decoded.channel_name, CHANNEL)

    def test_push_to_unknown_channel_is_refused_failed(self):
        client, _link = _connected_client({})
        answer = self._handler(client)(
            PATH_CHANNEL_DELIVERY, [b"\x0f" * 16, b"post"], None, None, None, None
        )
        self.assertEqual(answer, [False, "failed"])

    def test_malformed_push_is_refused_invalid(self):
        client, _link = _connected_client({})
        handler = self._handler(client)
        self.assertEqual(
            handler(PATH_CHANNEL_DELIVERY, "junk", None, None, None, None),
            [False, "invalid"],
        )
        self.assertEqual(
            handler(PATH_CHANNEL_DELIVERY, [b"\x01" * 17, b"post"], None, None, None, None),
            [False, "invalid"],
        )

    def test_push_that_fails_to_decode_is_refused_failed(self):
        client, _link = _connected_client({PATH_CHANNEL_SUBSCRIBE: [[True]]})
        client.subscribe_raw(CHANNEL)
        # A post that is not an RTID envelope for this channel cannot be kept.
        answer = self._handler(client)(
            PATH_CHANNEL_DELIVERY,
            [client.channel(CHANNEL)["channel_hash"], b"not-rtid"],
            None, None, None, None,
        )
        self.assertEqual(answer, [False, "failed"])

    def test_pull_all_drains_pages_and_decodes(self):
        _channel_identity, _channel_hash = derive_channel(CHANNEL)
        post = wrap_raw_channel_message(
            channel_identity=_channel_identity,
            sender_identity=RNS.Identity(),
            payload=b"queued delta",
        ).inner_blob
        script = {
            PATH_CHANNEL_SUBSCRIBE: [[True]],
            PATH_CHANNEL_PULL: [[True, [post], True], [True, [], False]],
        }
        client, _link = _connected_client(script)
        client.subscribe_raw(CHANNEL)
        received = []
        client.on_message = received.append
        count = client.pull_all(CHANNEL)
        self.assertEqual(count, 1)
        self.assertEqual(received[0].payload, b"queued delta")


class TestSessionLifecycle(unittest.TestCase):
    """Link close ends the session; forget and close reset state."""

    def test_link_close_resets_session(self):
        client, link = _connected_client({})
        self.assertTrue(client.hello_done)
        link.closed_callback(link)
        self.assertIsNone(client.link)
        self.assertFalse(client.hello_done)

    def test_connect_reuses_active_link(self):
        client, link = _connected_client({})
        # The active-link guard returns without re-dialling: a second connect
        # on the held link changes nothing (§3.1).
        client.connect(NODE_HASH)
        self.assertIs(client.link, link)

    def test_close_tears_down(self):
        client, link = _connected_client({})
        torn = []
        link.teardown = lambda: torn.append(True)
        client.close()
        self.assertEqual(torn, [True])
        self.assertIsNone(client.link)
        self.assertFalse(client.hello_done)


if __name__ == "__main__":
    unittest.main()
