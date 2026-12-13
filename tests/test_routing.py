"""Check the routing controls without changing a real worker."""
import json
import unittest
from unittest.mock import MagicMock, patch
import gi
gi.require_version("Gtk","4.0")
from pulse.ui import routing_view as routing


class RoutingTests(unittest.TestCase):
    def test_client_uses_only_loopback(self):
        self.assertIn(routing.BASE, ("http://127.0.0.1:8188", "http://127.0.0.1:8191"))
        with patch.object(routing, 'build_opener') as mock, patch.object(routing.json, 'load', return_value={}):
            routing.api("release", {"target": "worker"})
            req = mock.return_value.open.call_args.args[0]
            self.assertEqual(req.full_url, routing.BASE + "/duo/release")
            self.assertEqual(req.get_header('X-duo'), '1')
            self.assertEqual(json.loads(req.data), {"target": "worker"})

    def test_controls_follow_queue(self):
        if not routing.Gtk.init_check() or not routing.Gtk.Settings.get_default():
            self.skipTest("Display unavailable")
        view = routing.RoutingView(MagicMock())
        status = dict(mode="auto",local=dict(free=30000,total=96000,jobs=0,components=1),
                      remote=dict(free=23000,total=24000,running=1,queued=0,components=0),
                      runs=[],hidden=False)
        view.render(status)
        self.assertTrue(view.local.release.get_sensitive())
        self.assertFalse(view.remote.release.get_sensitive())
        self.assertFalse(view.clear.get_sensitive())
        status['remote']['running'] = 0
        view.render(status)
        self.assertTrue(view.remote.release.get_sensitive())
        view.render(None)
        self.assertFalse(view.local.release.get_sensitive())
        self.assertFalse(view.remote.release.get_sensitive())
